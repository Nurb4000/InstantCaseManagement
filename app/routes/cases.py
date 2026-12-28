import base64
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from types import SimpleNamespace
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, send_file, current_app, Response, abort
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from sqlalchemy import func, or_, case as sql_case
from sqlalchemy.orm import joinedload

from app import db
from app.csv_utils import (csv_response, csv_text, stream_csv_response,
                           _import_rows, _parse_import_fields)
from app.models import (Case, Comment, Attachment, User, Group, CaseState,
                        CaseType, CaseCategory, OLAEvent, SLAEvent,
                        EmailLog, Notification, AuditLog, CaseStateHistory,
                        OrgSetting, KnowledgeArticle, EmailTemplate,
                        InventoryItem, Tag, SavedView, CaseWatcher, CaseClock,
                        InboundReview)
from app.forms import CaseForm, CommentForm, AssignForm, EditCaseForm
from app.ola import start_ola, stop_ola, restart_ola, update_ola, get_ola_elapsed, get_ola_remaining_hours
from app.sla import start_sla, stop_sla, pause_sla, resume_sla, recalculate_sla, update_sla, get_sla_color, get_sla_pct, get_sla_remaining_hours
from app.email import notify_group_assignment, notify_user_assignment, notify_comment_added, notify_resolution, send_email
from app.notifications import create_notification, EVENT_LABELS
from app.attachments import (ALLOWED_EXTENSIONS, allowed_file,
                             save_attachment_payload)
from app.audit import log_audit
from app.routing import apply_routing
from app.state_transitions import apply_state_change
from app.access import (user_group_ids, can_view_case, can_manage_case,
                        scope_cases_for_staff)
from app.webhooks import dispatch_event
from app.reply_tokens import ensure_reply_token

cases_bp = Blueprint('cases', __name__)


def _inventory_item_choices(selected_id=None):
    """N1: visible items grouped by workgroup, plus a hidden current selection."""
    query = InventoryItem.query.outerjoin(Group)
    if selected_id:
        query = query.filter(db.or_(
            InventoryItem.hidden.is_(False), InventoryItem.id == selected_id))
    else:
        query = query.filter(InventoryItem.hidden.is_(False))
    items = query.order_by(Group.name, InventoryItem.name).all()
    return [(0, '— No inventory item —')] + [
        (item.id, f'{item.name} ({item.group.name})') for item in items]


def _search_filter(query, q, field='all'):
    """M9: one filter set for every case list and its CSV export.

    Related tables are matched with correlated EXISTS clauses rather than
    implicit joins, so the "All Fields" search cannot multiply rows or match a
    case because of an unrelated user/group row.
    """
    if not q:
        return query
    # M6: report drill-downs use stable sentinel labels for missing relations.
    if q == '(unassigned)' and field in ('group', 'assigned_to'):
        column = Case.assignment_group_id if field == 'group' else Case.assigned_to_id
        return query.filter(column.is_(None))
    if q == '(none)' and field == 'type':
        return query.filter(db.or_(Case.case_type.is_(None), Case.case_type == ''))
    if q == '(none)' and field == 'state':
        return query.filter(Case.state_id.is_(None))
    like = f'%{q}%'
    Submitter = db.aliased(User)
    Assignee = db.aliased(User)
    GroupAlias = db.aliased(Group)
    StateAlias = db.aliased(CaseState)
    field_map = {
        'title': Case.title.ilike(like),
        'description': Case.description.ilike(like),
        'type': Case.case_type.ilike(like),
        'category': Case.category.ilike(like),
        'status': Case.status.ilike(like),
        'submitted_for': Case.submitted_for.ilike(like),
        'priority': Case.priority.ilike(like),
        'id': Case.id == (int(q) if q.isdigit() else 0),
        'submitted_by': db.exists().where(db.and_(
            Submitter.id == Case.user_id, Submitter.username.ilike(like))),
        'assigned_to': db.exists().where(db.and_(
            Assignee.id == Case.assigned_to_id, Assignee.username.ilike(like))),
        'group': db.exists().where(db.and_(
            GroupAlias.id == Case.assignment_group_id, GroupAlias.name.ilike(like))),
        'state': db.exists().where(db.and_(
            StateAlias.id == Case.state_id, StateAlias.name.ilike(like))),
        'ola': Case.ola_status.ilike(like),
        'sla': Case.sla_status.ilike(like),
        'comments': db.exists().where(db.and_(
            Comment.case_id == Case.id, Comment.content.ilike(like))),
        'attachments': db.exists().where(db.and_(
            Attachment.case_id == Case.id, Attachment.filename.ilike(like))),
    }
    if field in field_map:
        return query.filter(field_map[field])
    return query.filter(db.or_(*field_map.values()))


def _parse_date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d')
    except (TypeError, ValueError):
        return None


def _date_filter(query, date_from, date_to):
    start = _parse_date(date_from) if date_from else None
    if start is not None:
        query = query.filter(Case.created_date >= start)
    end = _parse_date(date_to) if date_to else None
    if end is not None:
        query = query.filter(Case.created_date < end + timedelta(days=1))
    return query


def _live(query):
    """F5: exclude soft-deleted cases from a Case query."""
    return query.filter(Case.deleted_at.is_(None))


# M24: bounded case lists. Page size is configurable but capped so a crafted
# query string cannot force the server to materialise an entire table.
def _per_page(default=25):
    try:
        value = int(os.environ.get('CASE_PER_PAGE', default))
    except (TypeError, ValueError):
        value = default
    return max(1, min(100, value))


def _page_number(param='page', default=1):
    try:
        return max(1, int(request.args.get(param, default)))
    except (TypeError, ValueError):
        return default


def _case_page(query, per_page=None, page=None):
    """Paginate a case query, preserving filter args in template links."""
    return query.paginate(page=page or _page_number(),
                          per_page=per_page or _per_page(), error_out=False)


def _triage_order(query):
    """Global priority-first ordering so pages sort consistently (F4/M24)."""
    rank = sql_case(
        (Case.priority == 'P1', 1), (Case.priority == 'P2', 2),
        (Case.priority == 'P3', 3), (Case.priority == 'P4', 4),
        (Case.priority == 'P5', 5), else_=6)
    return query.order_by(rank.asc(), Case.created_date.desc(), Case.id.desc())


def unassigned_case_count(user):
    """F7: open, unassigned cases in the user's groups (excludes soft-deleted).

    Drives the staff nav badge. Returns 0 for non-staff users.
    """
    if not user.is_staff:
        return 0
    group_ids = user_group_ids(user)
    if not group_ids:
        return 0
    return _live(Case.query).filter(
        Case.assignment_group_id.in_(group_ids),
        Case.assigned_to_id.is_(None),
        Case.status != 'resolved',
    ).count()


# F6: near-duplicate detection. A case is treated as a duplicate when its title
# (or description) is both character-similar *and* shares most of its words with
# an existing active case. Requiring both signals stops two honest false
# positives: titles that share a long prefix but differ in one token
# ("Imported One" vs "Imported Two", "Quarterly Report Q1" vs "Q2") score high on
# character similarity yet have low word overlap, so they are correctly allowed.
_F6_TITLE_RATIO = 0.85
_F6_TITLE_JACCARD = 0.6
_F6_DESC_RATIO = 0.9
_F6_DESC_JACCARD = 0.5


def _norm_text(value):
    """Lowercase and collapse whitespace for stable string comparison."""
    return ' '.join((value or '').lower().split())


def _similarity(a, b):
    """Similarity ratio between two normalized strings (1.0 == identical)."""
    if not a and not b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _jaccard(a, b):
    """Fraction of shared tokens between two normalized strings (1.0 == identical)."""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    x, y = set(a.split()), set(b.split())
    return len(x & y) / float(len(x | y))


def _looks_duplicate(a_norm, b_norm, ratio_threshold, jaccard_threshold):
    """True when two normalized strings are near-duplicates under both signals."""
    return (_similarity(a_norm, b_norm) >= ratio_threshold
            and _jaccard(a_norm, b_norm) >= jaccard_threshold)


# M2: narrow candidates with indexed status/date columns and token LIKE
# predicates before running the O(n) similarity checks. Only a bounded slice of
# the newest, still-active candidates is compared instead of the whole table.
_F6_LOOKBACK_DAYS = int(os.environ.get('DUPLICATE_LOOKBACK_DAYS', '365'))
_F6_MAX_CANDIDATES = 250
_F6_STOPWORDS = {
    'the', 'and', 'for', 'with', 'that', 'this', 'from', 'have', 'will',
    'not', 'you', 'are', 'was', 'were', 'its', 'our', 'your', 'when',
    'into', 'please', 'about', 'there', 'their', 'has', 'had', 'can',
}


def _candidate_tokens(title, description):
    """Discriminating tokens used to pull a small candidate set from the DB."""
    tokens = set(_norm_text(title).split()) | set(_norm_text(description).split())
    tokens = {t for t in tokens if len(t) >= 4 and t not in _F6_STOPWORDS}
    return sorted(tokens, key=lambda t: (-len(t), t))[:8]


def _duplicate_candidates(title, description, user=None):
    """Active cases that share a token with the new submission.

    The date/status filters and token predicates are index-friendly; the
    fuzzy comparisons below only run over this small result set. Non-staff
    submitters only compare against their own cases; staff compare against
    cases in their groups unless they are admins.
    """
    tokens = _candidate_tokens(title, description)
    if not tokens:
        return []
    query = _live(Case.query)
    if user is not None:
        if user.is_admin:
            pass
        elif user.is_staff:
            query = scope_cases_for_staff(query, user)
        else:
            query = query.filter(Case.user_id == user.id)
    query = query.filter(or_(
        Case.created_date.is_(None),
        Case.created_date >= datetime.utcnow() - timedelta(days=_F6_LOOKBACK_DAYS),
    ))
    predicates = []
    for token in tokens:
        pattern = f'%{token}%'
        predicates.extend((Case.title.ilike(pattern),
                           Case.description.ilike(pattern)))
    return query.filter(or_(*predicates)).order_by(
        sql_case((Case.status == 'resolved', 1), else_=0),
        Case.created_date.desc(),
    ).limit(_F6_MAX_CANDIDATES).all()


def _find_duplicate_cases(title, description, user=None):
    """All active near-duplicates of the given title/description (M2)."""
    n_title = _norm_text(title)
    n_desc = _norm_text(description)
    matches = []
    for case in _duplicate_candidates(title, description, user=user):
        c_title = _norm_text(case.title)
        if n_title and _looks_duplicate(n_title, c_title, _F6_TITLE_RATIO, _F6_TITLE_JACCARD):
            matches.append(case)
            continue
        n_desc_existing = _norm_text(case.description or '')
        if n_desc and n_desc_existing and _looks_duplicate(n_desc, n_desc_existing, _F6_DESC_RATIO, _F6_DESC_JACCARD):
            matches.append(case)
    return matches


def _find_duplicate_case(title, description, user=None):
    """Backwards-compatible first-match helper used by the import path."""
    matches = _find_duplicate_cases(title, description, user=user)
    return matches[0] if matches else None


def _load_case(case_id):
    """F5: load a case by id, 404ing if it is missing or soft-deleted.

    ``Query.get()`` cannot run against a filtered query, so soft-deleted cases
    are filtered here explicitly rather than via ``_live``.
    """
    case = Case.query.get_or_404(case_id)
    if case.deleted_at is not None:
        abort(404)
    return case


def _retention_days():
    """M8: effective deleted-case retention from organization settings.

    The environment variable is only used to seed the setting during migration;
    the stored policy is authoritative so the UI and scheduler always agree.
    0 (or negative) means retention is disabled and deleted cases are kept.
    """
    try:
        days = int(OrgSetting.get().case_retention_days)
    except (AttributeError, TypeError, ValueError):
        days = 365
    return days if days > 0 else 0


def expired_cases(retention_days=None):
    """M8: soft-deleted cases eligible for a hard purge (used by preview/purge)."""
    days = _retention_days() if retention_days is None else retention_days
    if days <= 0:
        return []
    cutoff = datetime.utcnow() - timedelta(days=days)
    return (Case.query.filter(Case.deleted_at.isnot(None), Case.deleted_at < cutoff)
            .order_by(Case.deleted_at.asc()).all())


def purge_deleted_attachments(retention_days=None):
    """L5: physically remove attachments soft-deleted beyond retention.

    Returns the number of files cleaned up. A retention of 0 disables purging,
    matching deleted-case retention behaviour.
    """
    days = _retention_days() if retention_days is None else retention_days
    if days <= 0:
        return 0
    cutoff = datetime.utcnow() - timedelta(days=days)
    rows = (Attachment.query.filter(Attachment.deleted_at.isnot(None),
                                    Attachment.deleted_at < cutoff).all())
    for row in rows:
        try:
            if os.path.exists(row.filepath):
                os.remove(row.filepath)
        except OSError:
            # A missing/unlinkable file must not block metadata cleanup.
            pass
        db.session.delete(row)
    if rows:
        db.session.commit()
    return len(rows)


def purge_expired_cases(retention_days=None, actor_name=None):
    """F5/M8: hard-delete soft-deleted cases whose deletion predates retention.

    Returns the number of cases purged. A retention of 0 disables purging.
    Notifications and email logs keep their history but lose the case link;
    case-scoped state history is removed with the case.
    """
    from app.audit import log_audit, system_actor

    if retention_days is None:
        retention_days = _retention_days()
    if retention_days <= 0:
        return 0

    expired = expired_cases(retention_days)
    if not expired:
        return 0

    ids = [case.id for case in expired]
    cutoff = datetime.utcnow() - timedelta(days=retention_days)

    # M8: detach records whose history should outlive the case and drop those
    # that are meaningless without it. Done before the delete in one unit.
    Notification.query.filter(Notification.case_id.in_(ids)).update(
        {Notification.case_id: None}, synchronize_session=False)
    EmailLog.query.filter(EmailLog.case_id.in_(ids)).update(
        {EmailLog.case_id: None}, synchronize_session=False)
    Case.query.filter(Case.duplicate_of_id.in_(ids)).update(
        {Case.duplicate_of_id: None}, synchronize_session=False)
    KnowledgeArticle.query.filter(KnowledgeArticle.source_case_id.in_(ids)).update(
        {KnowledgeArticle.source_case_id: None}, synchronize_session=False)
    CaseStateHistory.query.filter(CaseStateHistory.case_id.in_(ids)).delete(
        synchronize_session=False)

    # M7: commit the deletions as one unit, then write audit rows. log_audit()
    # commits the shared session, so interleaving it with deletes would let an
    # audit failure roll back only part of the purge.
    purged = []
    for case in expired:
        deleted = (case.deleted_at or datetime.utcnow()).strftime('%Y-%m-%d')
        purged.append((case.id, case.title, deleted))
        db.session.delete(case)
    db.session.commit()

    actor = system_actor(actor_name)
    for case_id, title, deleted in purged:
        log_audit('case_purge', target_type='Case', target_id=case_id,
                  details=f'name="{title}" soft-deleted {deleted}',
                  user=actor)
    log_audit('case_purge_summary', target_type='Case',
              details=(f'count={len(purged)} retention_days={retention_days} '
                       f'cutoff={cutoff.strftime("%Y-%m-%d %H:%M:%S")}'),
              user=actor)
    return len(purged)


@cases_bp.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('cases.dashboard'))
    # The feature list on the public sign-in page is hidden by default.
    # Set MARKETING_ENABLED=true to show it.
    marketing_enabled = os.environ.get('MARKETING_ENABLED', 'false').lower() in ('1', 'true', 'yes')
    return render_template('index.html', marketing_enabled=marketing_enabled)


@cases_bp.route('/dashboard')
@login_required
def dashboard():
    q = request.args.get('q', '').strip()
    field = request.args.get('field', 'all')
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')

    def _base(query):
        return _date_filter(_search_filter(query, q, field), date_from, date_to)

    if current_user.is_staff:
        group_ids = user_group_ids(current_user)
        assigned_page = _case_page(_base(_live(Case.query).filter(
            Case.assigned_to_id == current_user.id,
            Case.status != 'resolved'
        )).order_by(Case.created_date.desc()),
            page=_page_number('assigned_page', _page_number()))
        unassigned_page = _case_page(_base(_live(Case.query).filter(
            Case.assignment_group_id.in_(group_ids) if group_ids else db.false(),
            Case.assigned_to_id == None,
            Case.status != 'resolved'
        )).order_by(Case.created_date.desc()),
            page=_page_number('unassigned_page'))
        team_page = _case_page(_base(_live(Case.query).filter(
            Case.assignment_group_id.in_(group_ids) if group_ids else db.false(),
            Case.assigned_to_id != None,
            Case.assigned_to_id != current_user.id,
            Case.status != 'resolved'
        )).order_by(Case.created_date.desc()),
            page=_page_number('team_page'))
        ola_colors = {}
        ola_times = {}
        sla_colors = {}
        sla_pcts = {}
        for case in (unassigned_page.items + team_page.items +
                     assigned_page.items):
            color = update_ola(case)
            if color:
                ola_colors[case.id] = color
                ola_times[case.id] = get_ola_elapsed(case)
            sla_color = update_sla(case)
            if sla_color:
                sla_colors[case.id] = sla_color
                sla_pcts[case.id] = get_sla_pct(case)
        # Persist the OLA/SLA status computed above so the stored
        # ola_status/sla_status columns stay in sync (mirrors all_cases()).
        db.session.commit()
        return render_template('staff_dashboard.html',
                               assigned_cases=assigned_page.items,
                               unassigned_cases=unassigned_page.items,
                               team_cases=team_page.items,
                               assigned_page=assigned_page,
                               unassigned_page=unassigned_page,
                               team_page=team_page,
                               ola_colors=ola_colors,
                               ola_times=ola_times,
                               sla_colors=sla_colors,
                               sla_pcts=sla_pcts,
                               list_params={'q': q, 'field': field,
                                            'date_from': date_from,
                                            'date_to': date_to},
                               q=q, field=field, date_from=date_from, date_to=date_to)
    else:
        user_page = _case_page(_base(_live(Case.query).filter_by(
            user_id=current_user.id)).order_by(Case.created_date.desc()))
        return render_template('user_dashboard.html', cases=user_page.items,
                               case_page=user_page,
                               list_params={'q': q, 'field': field,
                                            'date_from': date_from,
                                            'date_to': date_to},
                               q=q, field=field, date_from=date_from, date_to=date_to)


@cases_bp.route('/cases')
@login_required
def all_cases():
    if not current_user.is_staff and not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    q = request.args.get('q', '').strip()
    field = request.args.get('field', 'all')
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    show_resolved = request.args.get('resolved', '0') == '1'
    include_deleted = request.args.get('include_deleted') == '1'
    group_id = request.args.get('group_id', type=int)
    case_type = request.args.get('case_type', '').strip()
    priority = request.args.get('priority', '').strip().upper()
    status_filter = request.args.get('status', '').strip().lower()
    assignee_raw = request.args.get('assignee_id', '').strip()
    tag_filter = request.args.get('tag', '').strip()

    query = Case.query if include_deleted else _live(Case.query)
    query = scope_cases_for_staff(query, current_user)
    if not show_resolved:
        query = query.filter(Case.status != 'resolved')
    if group_id:
        query = query.filter(Case.assignment_group_id == group_id)
    if assignee_raw == 'unassigned':
        query = query.filter(Case.assigned_to_id.is_(None))
    elif assignee_raw.isdigit():
        query = query.filter(Case.assigned_to_id == int(assignee_raw))
    if case_type:
        query = query.filter(Case.case_type == case_type)
    if priority:
        query = query.filter(Case.priority == priority)
    if status_filter:
        query = query.filter(Case.status == status_filter)
    if tag_filter:
        query = query.filter(Case.tags.any(func.lower(Tag.name) == tag_filter.lower()))
    query = _date_filter(_search_filter(query, q, field), date_from, date_to)

    # M6: report drill-down for an SLA bucket (breached/at risk/on track/met).
    sla_bucket = request.args.get('sla_bucket', '')
    if sla_bucket:
        from app.routes.reports import _breached_case_ids, _sla_bucket_name
        candidates = query.order_by(Case.created_date.desc()).all()
        breach_ids = _breached_case_ids({c.id for c in candidates})
        cases = [c for c in candidates
                 if _sla_bucket_name(c, breach_ids) == sla_bucket]
        # F4: highest priority first, recency within a priority level.
        cases.sort(key=lambda c: c.priority_sort_key())
        page, per_page = _page_number(), _per_page()
        total = len(cases)
        cases = cases[(page - 1) * per_page:page * per_page]
        pages = max(1, (total + per_page - 1) // per_page)
        case_page = SimpleNamespace(
            page=page, pages=pages, total=total, items=cases,
            has_prev=page > 1, has_next=page < pages,
            prev_num=page - 1, next_num=page + 1)
    else:
        case_page = _case_page(_triage_order(query))
        cases = case_page.items
    for case in cases:
        update_ola(case)
        update_sla(case)
    db.session.commit()
    states = CaseState.query.filter_by(hidden=False).order_by(CaseState.sort_order).all()
    staff = User.query.filter(User.is_staff == True,
                              User.is_active.is_(True)).order_by(User.username).all()
    # M4: only offer transfer targets the actor is allowed to use.
    groups = Group.query.order_by(Group.name).all() if current_user.is_admin else \
        Group.query.filter(Group.id.in_(user_group_ids(current_user))).order_by(Group.name).all()
    list_params = {'q': q, 'field': field, 'date_from': date_from,
                   'date_to': date_to, 'resolved': 1 if show_resolved else 0}
    for key, value in (('sla_bucket', sla_bucket), ('group_id', group_id),
                       ('assignee_id', assignee_raw), ('case_type', case_type),
                       ('priority', priority), ('status', status_filter),
                       ('tag', tag_filter),
                       ('include_deleted', '1' if include_deleted else '')):
        if value:
            list_params[key] = value
    saved_views = (SavedView.query.filter(or_(
        SavedView.user_id == current_user.id, SavedView.is_shared.is_(True)))
        .order_by(SavedView.name).all())
    all_tags = Tag.query.order_by(Tag.name).all()
    return render_template('admin/cases.html', cases=cases,
                            case_page=case_page, list_params=list_params,
                            show_resolved=show_resolved,
                            q=q, field=field, date_from=date_from, date_to=date_to,
                            states=states, staff=staff, groups=groups,
                            priorities=Case.PRIORITY_LEVELS,
                            priority_labels=Case.PRIORITY_LABELS,
                            saved_views=saved_views, all_tags=all_tags,
                            current_query=request.query_string.decode('utf-8'),
                            tag_filter=tag_filter)


def _notification_params():
    """Query params that must survive notification actions/pagination."""
    return {k: request.args.get(k) for k in ('scope', 'event_type', 'page')
            if request.args.get(k)}


@cases_bp.route('/notifications')
@login_required
def notifications():
    """F7/M3: filterable notification center with archive/read management."""
    page = request.args.get('page', 1, type=int)
    scope = request.args.get('scope', 'inbox')
    event_type = request.args.get('event_type', '').strip()
    query = Notification.query.filter_by(recipient_id=current_user.id)
    if scope == 'unread':
        query = query.filter_by(is_read=False, archived_at=None)
    elif scope == 'read':
        query = query.filter_by(is_read=True, archived_at=None)
    elif scope == 'archived':
        query = query.filter(Notification.archived_at.isnot(None))
    else:
        scope = 'inbox'
        query = query.filter_by(archived_at=None)
    if event_type:
        query = query.filter_by(event_type=event_type)
    q = query.order_by(Notification.created_at.desc()).paginate(
        page=page, per_page=25, error_out=False)
    return render_template('notifications.html', items=q.items, pagination=q,
                           scope=scope, event_type=event_type,
                           event_labels=EVENT_LABELS)


@cases_bp.route('/notifications/<int:notif_id>/read', methods=['POST'])
@login_required
def notification_read(notif_id):
    notif = Notification.query.get_or_404(notif_id)
    if notif.recipient_id != current_user.id:
        flash('Access denied')
        return redirect(url_for('cases.notifications'))
    notif.is_read = True
    notif.read_at = notif.read_at or datetime.utcnow()
    db.session.commit()
    return redirect(url_for('cases.notifications', **_notification_params()))


@cases_bp.route('/notifications/read-all', methods=['POST'])
@login_required
def notifications_read_all():
    Notification.query.filter_by(recipient_id=current_user.id, is_read=False,
                                 archived_at=None).update(
        {'is_read': True, 'read_at': datetime.utcnow()}, synchronize_session=False)
    db.session.commit()
    return redirect(url_for('cases.notifications', **_notification_params()))


@cases_bp.route('/notifications/<int:notif_id>/archive', methods=['POST'])
@login_required
def notification_archive(notif_id):
    notif = Notification.query.get_or_404(notif_id)
    if notif.recipient_id != current_user.id:
        flash('Access denied')
        return redirect(url_for('cases.notifications'))
    notif.archived_at = datetime.utcnow()
    db.session.commit()
    flash('Notification archived')
    return redirect(url_for('cases.notifications', **_notification_params()))


@cases_bp.route('/notifications/<int:notif_id>/restore', methods=['POST'])
@login_required
def notification_restore(notif_id):
    notif = Notification.query.get_or_404(notif_id)
    if notif.recipient_id != current_user.id:
        flash('Access denied')
        return redirect(url_for('cases.notifications'))
    notif.archived_at = None
    db.session.commit()
    flash('Notification restored to inbox')
    return redirect(url_for('cases.notifications', **_notification_params()))


@cases_bp.route('/notifications/archive-read', methods=['POST'])
@login_required
def notifications_archive_read():
    Notification.query.filter_by(recipient_id=current_user.id, is_read=True,
                                 archived_at=None).update(
        {'archived_at': datetime.utcnow()}, synchronize_session=False)
    db.session.commit()
    flash('Read notifications archived')
    return redirect(url_for('cases.notifications', **_notification_params()))



CASE_CSV_HEADER = ['ID', 'Title', 'Description', 'Submitted By', 'Submitted For',
                   'Submitted For Email', 'Assigned To', 'Group', 'State', 'Status', 'Type', 'Category',
                   'Created', 'Resolved', 'Priority', 'SLA Status',
                   'SLA Remaining (h)', 'SLA Paused (s)', 'OLA Status',
                   'OLA Remaining (h)', 'Inventory Item']


def _case_csv_row(c):
    """M5/M9: one triage-complete row shared by list and streaming exports."""
    def hours(value):
        return '' if value is None else f'{value:.2f}'

    # Exports may be generated from a POST (bulk export) where the timer
    # columns have not been refreshed; don't mutate rows just to export.
    return [c.id, c.title, c.description, c.user.username,
            c.submitted_for or '', c.submitted_for_email or '',
            c.assigned_to.username if c.assigned_to else '',
            c.assignment_group.name if c.assignment_group else '',
            c.state.name if c.state else '', c.status, c.case_type,
            c.category, c.created_date, c.resolved_date or '',
            c.priority or '', c.sla_status or '',
            hours(get_sla_remaining_hours(c)),
            c.sla_total_paused_seconds or 0,
            c.ola_status or '', hours(get_ola_remaining_hours(c)),
            c.inventory_item.name if c.inventory_item else '']


def _csv_response(cases, filename):
    """Export an explicitly selected list of cases (e.g. bulk selection)."""
    return csv_response([CASE_CSV_HEADER] + [_case_csv_row(c) for c in cases],
                        filename)


def _stream_case_csv(query, filename):
    """M24: export a potentially large case query in bounded batches."""
    def rows():
        yield CASE_CSV_HEADER
        stream_query = query.options(
            joinedload(Case.user), joinedload(Case.assigned_to),
            joinedload(Case.assignment_group), joinedload(Case.state),
            joinedload(Case.inventory_item))
        for case in stream_query.yield_per(500):
            yield _case_csv_row(case)

    return stream_csv_response(rows(), filename)


def _export_query(base=None):
    """M9/M24: shared filters for case-list CSV exports."""
    query = base if base is not None else _live(Case.query)
    return _date_filter(_search_filter(query, request.args.get('q', '').strip(),
                                       request.args.get('field', 'all')),
                        request.args.get('date_from', ''),
                        request.args.get('date_to', ''))


@cases_bp.route('/export/assigned')
@login_required
def export_assigned():
    if not current_user.is_staff:
        return redirect(url_for('cases.dashboard'))
    query = _export_query(_live(Case.query).filter(
        Case.assigned_to_id == current_user.id, Case.status != 'resolved'))
    return _stream_case_csv(query.order_by(Case.created_date.desc()),
                            'assigned_cases.csv')


@cases_bp.route('/export/unassigned')
@login_required
def export_unassigned():
    if not current_user.is_staff:
        return redirect(url_for('cases.dashboard'))
    group_ids = user_group_ids(current_user)
    query = _live(Case.query).filter(
        Case.assignment_group_id.in_(group_ids) if group_ids else db.false(),
        Case.assigned_to_id == None, Case.status != 'resolved')
    return _stream_case_csv(
        _export_query(query).order_by(Case.created_date.desc()),
        'unassigned_cases.csv')


@cases_bp.route('/export/team')
@login_required
def export_team():
    if not current_user.is_staff:
        return redirect(url_for('cases.dashboard'))
    group_ids = user_group_ids(current_user)
    query = _live(Case.query).filter(
        Case.assignment_group_id.in_(group_ids) if group_ids else db.false(),
        Case.assigned_to_id != None,
        Case.assigned_to_id != current_user.id, Case.status != 'resolved')
    return _stream_case_csv(
        _export_query(query).order_by(Case.created_date.desc()),
        'team_cases.csv')


@cases_bp.route('/export/user')
@login_required
def export_user():
    query = _export_query(_live(Case.query).filter_by(user_id=current_user.id))
    return _stream_case_csv(query.order_by(Case.created_date.desc()),
                            'my_cases.csv')


@cases_bp.route('/export/all')
@login_required
def export_all_cases():
    if not current_user.is_staff:
        return redirect(url_for('cases.dashboard'))
    show_resolved = request.args.get('resolved', '0') == '1'
    query = scope_cases_for_staff(_live(Case.query), current_user)
    if not show_resolved:
        query = query.filter(Case.status != 'resolved')
    return _stream_case_csv(
        _export_query(query).order_by(Case.created_date.desc()),
        'all_cases.csv')


@cases_bp.route('/submit_case', methods=['GET', 'POST'])
@login_required
def submit_case():
    # M19: unverified self-registered accounts cannot create cases until they
    # prove control of the address that will receive case notifications.
    if not current_user.email_verified_at:
        flash('Please verify your email address before submitting a case.',
              'error')
        return redirect(url_for('cases.dashboard'))
    form = CaseForm()
    form.case_type.choices = [('', 'Select a type')] + [(t.name, t.name) for t in CaseType.query.order_by(CaseType.sort_order).all()]
    form.category.choices = [('', 'Select a category')] + [(c.name, c.name) for c in CaseCategory.query.filter_by(hidden=False).order_by(CaseCategory.sort_order).all()]
    # F4: offer the P1-P5 triage levels; default new cases to Medium (P3).
    form.priority.choices = [('', 'Not set')] + [(p, Case.PRIORITY_LABELS[p]) for p in Case.PRIORITY_LEVELS]
    # N1: optionally link one workgroup-owned inventory item.
    form.inventory_item_id.choices = _inventory_item_choices()
    new_state = CaseState.query.filter_by(name='New').first()
    if current_user.is_staff:
        states = CaseState.query.filter_by(hidden=False).order_by(CaseState.sort_order).all()
        form.state_id.choices = [(s.id, s.name) for s in states]
    else:
        del form.state_id
    if not form.submitted_for.data:
        form.submitted_for.data = current_user.username
    if form.validate_on_submit():
        # F6/M2: surface possible duplicates with links, then let the submitter
        # explicitly override with a reason. The override keeps a link back to
        # the case it resembles so staff can review or merge it later.
        duplicates = _find_duplicate_cases(form.title.data, form.description.data,
                                            user=current_user)
        confirmed = request.form.get('confirm_duplicate') == '1'
        if duplicates and not confirmed:
            flash(
                f'A nearly identical case already exists — "{duplicates[0].title}" '
                f'(#{duplicates[0].id}). Review it, or explain why this is a '
                f'separate request before creating it anyway.',
                'error',
            )
            return render_template('submit_duplicate.html', form=form,
                                   duplicates=duplicates)
        reason = (request.form.get('duplicate_reason') or '').strip() if duplicates else ''
        if duplicates and not reason:
            flash('A reason is required to submit a possible duplicate', 'error')
            return render_template('submit_duplicate.html', form=form,
                                   duplicates=duplicates)
        case = Case(
            title=form.title.data,
            description=form.description.data,
            case_type=form.case_type.data,
            category=form.category.data,
            user_id=current_user.id,
            state_id=form.state_id.data if current_user.is_staff and form.state_id.data else (new_state.id if new_state else None),
            submitted_for=form.submitted_for.data,
            submitted_for_email=(form.submitted_for_email.data or '').strip() or None,
            # F4: default to Medium (P3) when not chosen or invalid.
            priority=form.priority.data if form.priority.data in Case.PRIORITY_LEVELS else Case.PRIORITY_DEFAULT,
            duplicate_of_id=duplicates[0].id if duplicates else None,
            inventory_item_id=form.inventory_item_id.data or None,
            service_tier=(form.service_tier.data or '').strip() or None,
        )
        ensure_reply_token(case)
        db.session.add(case)
        db.session.flush()
        if duplicates:
            log_audit('duplicate_override', target_type='Case', target_id=case.id,
                      details=f'possible_duplicate_id={duplicates[0].id} '
                              f'reason="{reason}" by={current_user.username}')
        # H6: route by configurable rules instead of a literal Triage group.
        apply_routing(case, overwrite=True, actor=current_user)
        db.session.commit()
        if case.assignment_group_id:
            start_ola(case)
        start_sla(case)
        group_notify_ok = notify_group_assignment(case)
        flash('Case submitted successfully')
        if not group_notify_ok:
            flash('Case submitted, but the group notification email could not be sent (SMTP error).', 'error')
        dispatch_event('case.created', {
            'case_id': case.id, 'title': case.title,
            'priority': case.priority, 'user_id': case.user_id}, case.id)
        return redirect(url_for('cases.dashboard'))
    return render_template('submit_case.html', form=form)


@cases_bp.route('/case/<int:case_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_case(case_id):
    case = _load_case(case_id)
    if not can_view_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    if not current_user.is_staff and case.status == 'resolved':
        flash('Cannot edit a resolved case')
        return redirect(url_for('cases.view_case', case_id=case_id))

    form = EditCaseForm(obj=case)
    form.case_type.choices = [('', 'Select a type')] + [(t.name, t.name) for t in CaseType.query.filter_by(hidden=False).order_by(CaseType.sort_order).all()]
    form.category.choices = [('', 'Select a category')] + [(c.name, c.name) for c in CaseCategory.query.filter_by(hidden=False).order_by(CaseCategory.sort_order).all()]
    # F4: pre-select the current priority and offer the P1-P5 levels.
    form.priority.choices = [('', 'Not set')] + [(p, Case.PRIORITY_LABELS[p]) for p in Case.PRIORITY_LEVELS]
    # N1: keep a hidden item selectable while it remains linked to this case.
    form.inventory_item_id.choices = _inventory_item_choices(case.inventory_item_id)
    if current_user.is_staff:
        states = CaseState.query.filter_by(hidden=False).order_by(CaseState.sort_order).all()
        form.state_id.choices = [(s.id, s.name) for s in states]
    else:
        del form.state_id

    if form.validate_on_submit():
        old_state_id = case.state_id
        old_type_name = case.case_type

        case.title = form.title.data
        case.description = form.description.data
        case.case_type = form.case_type.data
        case.category = form.category.data
        case.submitted_for = form.submitted_for.data
        case.submitted_for_email = (form.submitted_for_email.data or '').strip() or None
        case.inventory_item_id = form.inventory_item_id.data or None
        case.service_tier = (form.service_tier.data or '').strip() or None
        # F4: update priority only when a valid level is chosen; otherwise leave
        # the existing value untouched.
        if form.priority.data in Case.PRIORITY_LEVELS:
            case.priority = form.priority.data

        state_changed = False
        if current_user.is_staff:
            new_state_id = form.state_id.data if form.state_id.data else None
            if new_state_id != old_state_id:
                reason = (form.state_change_reason.data or '').strip()
                # M10: shared guard + structured history for single and bulk edits.
                applied, message = apply_state_change(
                    case, new_state_id, current_user, reason)
                if not applied:
                    flash(message, 'error')
                    return render_template('edit_case.html', form=form, case=case)
                state_changed = True
            else:
                case.state_id = new_state_id

        db.session.commit()

        # SLA handling — H4: use the same configurable helper as bulk changes.
        # M10: audit/history/notifications are recorded by apply_state_change().
        if state_changed:
            _apply_state_sla_effect(case, old_state_id)

        # Recalculate SLA if case type changed
        if case.case_type != old_type_name:
            recalculate_sla(case, old_type_name=old_type_name)

        log_audit('case_edit', target_type='Case', target_id=case.id,
                  details=f'title="{case.title}" state_id={case.state_id} '
                          f'priority={case.priority}')
        flash('Case updated successfully')
        return redirect(url_for('cases.view_case', case_id=case_id))

    if current_user.is_staff:
        form.state_id.data = case.state_id
    return render_template('edit_case.html', form=form, case=case)


@cases_bp.route('/case/<int:case_id>')
@login_required
def view_case(case_id):
    case = _load_case(case_id)
    if not can_view_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))

    comment_form = CommentForm()
    assign_form = AssignForm()

    if can_manage_case(current_user, case):
        if current_user.is_admin:
            group_users = User.query.filter_by(is_staff=True, is_active=True).order_by(User.username).all()
        else:
            group_ids = user_group_ids(current_user)
            group_users = User.query.filter(
                User.is_staff == True,
                User.is_active.is_(True),
                User.groups.any(Group.id.in_(group_ids))
            ).order_by(User.username).all()
        assign_form.assigned_to.choices = [
            (u.id, u.username) for u in group_users
        ]
    else:
        assign_form.assigned_to.choices = []

    all_groups = Group.query.order_by(Group.name).all() if current_user.is_admin else []

    ola_color = update_ola(case)
    ola_elapsed = get_ola_elapsed(case)
    sla_color = update_sla(case)
    sla_pct = get_sla_pct(case)
    # F8: remaining business hours for the SLA/OLA countdown UI.
    ola_remaining = get_ola_remaining_hours(case)
    sla_remaining = get_sla_remaining_hours(case)

    return render_template('view_case.html', case=case,
                            attachments=[a for a in case.attachments
                                         if a.deleted_at is None],
                            comment_form=comment_form,
                            assign_form=assign_form,
                            all_groups=all_groups,
                            ola_color=ola_color,
                            ola_elapsed=ola_elapsed,
                            ola_remaining=ola_remaining,
                            sla_color=sla_color,
                            sla_pct=sla_pct,
                            sla_remaining=sla_remaining,
                            email_templates=EmailTemplate.query.order_by(
                                EmailTemplate.name).all(),
                            all_tags=Tag.query.order_by(Tag.name).all(),
                            is_watching=any(w.user_id == current_user.id
                                            for w in case.watchers),
                            quick_updates_sent=[c for c in case.comments
                                                if c.is_system])


@cases_bp.route('/case/<int:case_id>/comment', methods=['POST'])
@login_required
def add_comment(case_id):
    case = _load_case(case_id)
    if not can_view_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    form = CommentForm()
    if form.validate_on_submit():
        # M11: only staff may mark a note internal. A submitter cannot smuggle
        # one past the guard by posting the field directly.
        is_internal = bool(current_user.is_staff and request.form.get('is_internal'))
        comment = Comment(
            content=form.content.data,
            user_id=current_user.id,
            case_id=case_id,
            is_internal=is_internal,
        )
        db.session.add(comment)
        db.session.commit()
        log_audit('case_comment', target_type='Case', target_id=case.id,
                  details=f'comment_id={comment.id} internal={is_internal} '
                          f'by={current_user.username}')
        # Watchers and staff @mentions get in-app notifications.
        notified_ids = {current_user.id}
        if case.assigned_to_id:
            notified_ids.add(case.assigned_to_id)
        for watcher in case.watchers:
            if watcher.user_id in notified_ids or watcher.user is None:
                continue
            create_notification(case, watcher.user, 'comment',
                                f'New comment on case #{case.id}',
                                f'{current_user.username} added a comment.')
            notified_ids.add(watcher.user_id)
        for username in set(re.findall(r'@([A-Za-z0-9_.-]+)', form.content.data or '')):
            mentioned = User.query.filter(func.lower(User.username) == username.lower(),
                                          User.is_staff == True,
                                          User.is_active.is_(True)).first()
            if mentioned and mentioned.id not in notified_ids:
                create_notification(case, mentioned, 'comment',
                                    f'You were mentioned on case #{case.id}',
                                    f'{current_user.username} mentioned you.')
                notified_ids.add(mentioned.id)
        dispatch_event('case.commented', {
            'case_id': case.id, 'comment_id': comment.id,
            'author_id': current_user.id, 'is_internal': is_internal}, case.id)
        # Internal notes never generate customer email. Staff recipients still
        # get an in-app notification; public comments keep the existing email
        # path plus a matching in-app record.
        if is_internal:
            recipients = [case.assigned_to] if (
                case.assigned_to and case.assigned_to.is_staff and
                case.assigned_to.id != current_user.id) else []
            for recipient in recipients:
                create_notification(
                    case, recipient, 'comment',
                    f'Internal note on case #{case.id}',
                    f'{current_user.username} added an internal note.')
            comment_notify_ok = True
        else:
            # notify_comment_added records the matching in-app 'comment' event
            # for the same staff recipient (M3).
            comment_notify_ok = notify_comment_added(comment, case, current_user)
        flash('Internal note added' if is_internal else 'Comment added successfully')
        if not comment_notify_ok:
            flash('Comment added, but the notification email could not be sent (SMTP error).', 'error')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/assign', methods=['POST'])
@login_required
def assign_case(case_id):
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    case = _load_case(case_id)
    if not can_manage_case(current_user, case):
        flash('You are not a member of this case\'s group')
        return redirect(url_for('cases.view_case', case_id=case_id))
    form = AssignForm()
    if current_user.is_admin:
        group_users = User.query.filter_by(is_staff=True, is_active=True).order_by(User.username).all()
    else:
        group_ids = user_group_ids(current_user)
        group_users = User.query.filter(
            User.is_staff == True,
            User.is_active.is_(True),
            User.groups.any(Group.id.in_(group_ids))
        ).all()
    form.assigned_to.choices = [(u.id, u.username) for u in group_users]
    if form.validate_on_submit():
        user = User.query.get(form.assigned_to.data)
        if user and (not user.is_active or not user.is_staff):
            user = None
        if user:
            assigned = False
            if current_user.is_admin:
                case.assigned_to_id = user.id
                stop_ola(case)
                db.session.commit()
                assigned = True
            else:
                user_group_ids_set = set(g.id for g in user.groups)
                if set(group_ids) & user_group_ids_set:
                    case.assigned_to_id = user.id
                    stop_ola(case)
                    db.session.commit()
                    assigned = True
            if assigned:
                log_audit('case_assign', target_type='Case', target_id=case.id,
                          details=f'assignee={user.username} by={current_user.username}')
                notify_ok = notify_user_assignment(case, user)
                flash('Case assigned successfully')
                if not notify_ok:
                    flash('Case assigned, but the assignment email could not be sent (SMTP error).', 'error')
            else:
                flash('Invalid assignment')
        else:
            flash('Invalid assignment')
    return redirect(url_for('cases.dashboard'))


@cases_bp.route('/case/<int:case_id>/resolve', methods=['POST'])
@login_required
def resolve_case(case_id):
    case = _load_case(case_id)
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    if not can_manage_case(current_user, case):
        flash('You are not a member of this case\'s group')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if case.status == 'resolved':
        flash('Case is already resolved')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if case.assigned_to_id != current_user.id:
        flash('Only the assigned staff member can resolve this case')
        return redirect(url_for('cases.view_case', case_id=case_id))
    reason = (request.form.get('resolve_reason') or '').strip()
    if not reason:
        flash('A resolution reason is required')
        return redirect(url_for('cases.view_case', case_id=case_id))
    from app.case_lifecycle import resolve_case as resolve_case_record
    applied, resolution_notify_ok = resolve_case_record(
        case, current_user, reason)
    if not applied:
        flash('Case is already resolved')
        return redirect(url_for('cases.view_case', case_id=case_id))
    flash('Case resolved successfully')
    if not resolution_notify_ok:
        flash('Case resolved, but the resolution email could not be sent (SMTP error).', 'error')
    return redirect(url_for('cases.dashboard'))


def _perform_reopen(case, reason, actor):
    """H7/M4: shared reopen logic for the single-case and bulk routes.

    Authorization and input validation stay in the caller; this function only
    mutates the case and records the accompanying history/notifications.
    """
    case.status = 'open'
    case.resolved_date = None
    case.reopened_at = datetime.utcnow()
    case.reopened_by_id = actor.id
    case.reopen_reason = reason
    db.session.add(Comment(
        content=f'Case reopened: {reason}',
        user_id=actor.id,
        case_id=case.id,
        is_system=True,
    ))
    db.session.commit()

    # A reopen is a fresh resolution cycle: restart the resolution clock, plus
    # the pickup clock while the case remains unassigned.
    start_sla(case)
    state = CaseState.query.get(case.state_id) if case.state_id else None
    if state is not None and state.pauses_sla:
        pause_sla(case, reason=state.name)
    if case.assigned_to_id is None:
        start_ola(case)

    log_audit('case_reopen', target_type='Case', target_id=case.id,
              details=f'by={actor.username} reason="{reason}"')
    title = f'Case #{case.id} reopened'
    body = f'"{case.title}" was reopened by {actor.username}: {reason}'
    create_notification(case, case.user, 'reopened', title, body)
    if case.assigned_to_id:
        create_notification(case, case.assigned_to, 'reopened', title, body)
    dispatch_event('case.reopened', {
        'case_id': case.id, 'reopened_by_id': actor.id, 'reason': reason}, case.id)


@cases_bp.route('/case/<int:case_id>/reopen', methods=['POST'])
@login_required
def reopen_case(case_id):
    """H7: return a resolved case to the open queue with an audited reason."""
    case = _load_case(case_id)
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    if not can_manage_case(current_user, case):
        flash('You are not a member of this case\'s group')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if case.status != 'resolved':
        flash('Only resolved cases can be reopened')
        return redirect(url_for('cases.view_case', case_id=case_id))
    reason = (request.form.get('reopen_reason') or '').strip()
    if not reason:
        flash('A reason is required to reopen this case')
        return redirect(url_for('cases.view_case', case_id=case_id))

    _perform_reopen(case, reason, current_user)
    flash('Case reopened')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/take', methods=['POST'])
@login_required
def take_case(case_id):
    case = _load_case(case_id)
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    if not can_manage_case(current_user, case):
        flash('You are not a member of this case\'s group')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if case.status == 'resolved':
        flash('Resolved cases cannot be taken')
        return redirect(url_for('cases.view_case', case_id=case_id))
    case.assigned_to_id = current_user.id
    stop_ola(case)
    db.session.commit()
    log_audit('case_take', target_type='Case', target_id=case.id,
              details=f'by={current_user.username}')
    flash('You have taken ownership of this case')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/transfer', methods=['POST'])
@login_required
def transfer_case(case_id):
    case = _load_case(case_id)
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    group_id = request.form.get('group_id', type=int)
    if not group_id:
        flash('No group selected')
        return redirect(url_for('cases.view_case', case_id=case_id))
    target_group = Group.query.get(group_id)
    if not target_group:
        flash('Invalid group')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if not current_user.is_admin and target_group not in current_user.groups:
        flash('You can only transfer cases to groups you belong to')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if not can_manage_case(current_user, case):
        flash('You are not a member of this case\'s current group')
        return redirect(url_for('cases.view_case', case_id=case_id))
    case.assignment_group_id = group_id
    case.assigned_to_id = None
    db.session.commit()
    restart_ola(case)
    log_audit('case_transfer', target_type='Case', target_id=case.id,
              details=f'group="{target_group.name}" by={current_user.username}')
    transfer_notify_ok = notify_group_assignment(case, event_type='transferred')
    dispatch_event('case.transferred', {
        'case_id': case.id, 'group_id': case.assignment_group_id,
        'by_id': current_user.id}, case.id)
    create_notification(
        case, case.user, 'transferred',
        f'Case #{case.id} transferred',
        f'"{case.title}" was transferred to "{target_group.name}".')
    flash(f'Case transferred to {target_group.name}')
    if not transfer_notify_ok:
        flash('Case transferred, but the notification email could not be sent (SMTP error).', 'error')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/merge', methods=['POST'])
@login_required
def merge_duplicate(case_id):
    """M2: merge a flagged duplicate into this case, keeping all its history."""
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    primary = _load_case(case_id)
    if not can_manage_case(current_user, primary):
        flash('You can only merge cases in your groups')
        return redirect(url_for('cases.view_case', case_id=case_id))
    duplicate_id = request.form.get('duplicate_id', type=int)
    reason = (request.form.get('merge_reason') or '').strip()
    if not duplicate_id or duplicate_id == primary.id:
        flash('Select a different case to merge')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if not reason:
        flash('A reason is required to merge cases')
        return redirect(url_for('cases.view_case', case_id=case_id))
    duplicate = _load_case(duplicate_id)
    if not current_user.is_admin:
        allowed = set(user_group_ids(current_user))
        def _may_merge(c):
            return (c.assignment_group_id in allowed or
                    c.user_id == current_user.id)
        if not (_may_merge(primary) and _may_merge(duplicate)):
            flash('You can only merge cases in your groups')
            return redirect(url_for('cases.view_case', case_id=case_id))

    # Files are stored under UUIDs, so only the DB ownership needs to move.
    for model in (Comment, Attachment, OLAEvent, SLAEvent, EmailLog,
                  Notification, CaseStateHistory):
        model.query.filter_by(case_id=duplicate.id).update(
            {'case_id': primary.id}, synchronize_session=False)
    KnowledgeArticle.query.filter_by(source_case_id=duplicate.id).update(
        {'source_case_id': primary.id}, synchronize_session=False)
    # Keep any further overrides pointing at the surviving case.
    Case.query.filter_by(duplicate_of_id=duplicate.id).update(
        {'duplicate_of_id': primary.id}, synchronize_session=False)
    duplicate.duplicate_of_id = primary.id
    duplicate.deleted_at = datetime.utcnow()
    db.session.commit()
    log_audit('case_merge', target_type='Case', target_id=primary.id,
              details=f'merged_case_id={duplicate.id} reason="{reason}" '
                      f'by={current_user.username}')
    create_notification(
        primary, primary.user, 'merged',
        f'Case #{duplicate.id} merged into #{primary.id}',
        f'The duplicate case was merged with this one: {reason}')
    flash(f'Case #{duplicate.id} merged into #{primary.id}')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/admin/cases/duplicates')
@login_required
def duplicate_review():
    """M2: staff queue of submissions deliberately kept as separate cases."""
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    overrides = scope_cases_for_staff(_live(Case.query), current_user).filter(
        Case.duplicate_of_id.isnot(None)).order_by(Case.created_date.desc()).all()
    reasons = {}
    for override in overrides:
        audit = AuditLog.query.filter_by(
            action='duplicate_override', target_id=override.id).order_by(
                AuditLog.timestamp.desc()).first()
        reasons[override.id] = audit.details if audit else ''
    return render_template('admin/duplicates.html', overrides=overrides,
                           reasons=reasons)


@cases_bp.route('/upload_attachment/<int:case_id>', methods=['POST'])
@login_required
def upload_attachment(case_id):
    case = _load_case(case_id)
    if not can_view_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    if 'file' not in request.files:
        flash('No file selected')
        return redirect(url_for('cases.view_case', case_id=case_id))
    file = request.files['file']
    if file.filename == '':
        flash('No file selected')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if not allowed_file(file.filename):
        flash('File type not allowed')
        return redirect(url_for('cases.view_case', case_id=case_id))

    payload = file.read()
    replaced = None
    replacement_id = request.form.get('replace_attachment_id', '').strip()
    if replacement_id.isdigit():
        replaced = Attachment.query.filter_by(
            id=int(replacement_id), case_id=case_id).first()
        if replaced is None or replaced.deleted_at is not None:
            flash('The attachment selected for replacement is unavailable',
                  'error')
            return redirect(url_for('cases.view_case', case_id=case_id))

    try:
        attachment = save_attachment_payload(
            case_id, file.filename, payload, uploader_id=current_user.id,
            replaced=replaced)
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('cases.view_case', case_id=case_id))
    db.session.add(attachment)
    db.session.commit()
    action = 'case_attachment_replace' if replaced else 'case_attachment_upload'
    details = (f'filename="{attachment.filename}" size={attachment.size_bytes} '
               f'sha256={attachment.checksum_sha256} '
               f'by={current_user.username}')
    if replaced:
        details += f' replaces_id={replaced.id} replaces="{replaced.filename}"'
    log_audit(action, target_type='Case', target_id=case.id, details=details)
    flash('File replaced successfully' if replaced else 'File uploaded successfully')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/email-customer', methods=['POST'])
@login_required
def email_customer(case_id):
    case = _load_case(case_id)
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    if not can_manage_case(current_user, case):
        flash('You are not a member of this case\'s group')
        return redirect(url_for('cases.view_case', case_id=case_id))
    from app.email import send_email_result, render_named_template
    subject = request.form.get('subject', '').strip()
    body = request.form.get('body', '').strip()
    template_id = request.form.get('email_template', '').strip()
    if template_id:
        template = EmailTemplate.query.get(int(template_id)) \
            if template_id.isdigit() else None
        if template is None:
            flash('Unknown email template')
            return redirect(url_for('cases.view_case', case_id=case_id))
        subject, body = render_named_template(
            template.name, template.subject, template.body,
            case_id=case.id, title=case.title, recipient=case.customer_email)
    if not subject or not body:
        flash('Subject and body are required')
        return redirect(url_for('cases.view_case', case_id=case_id))
    to = case.customer_email
    if not to:
        flash('No recipient email available')
        return redirect(url_for('cases.view_case', case_id=case_id))
    log_audit('case_email', target_type='Case', target_id=case.id,
              details=f'to={to} subject="{subject}" by={current_user.username}')
    sent, status = send_email_result(
        to, f'[Case #{case.id}] {subject}', body, case_id=case.id)
    if status == 'sent':
        flash(f'Email sent to {to}')
    elif status == 'logged':
        flash(f'Email for {to} was logged locally (SMTP is not configured)')
    elif status == 'disabled':
        flash('Email delivery is disabled (EMAIL_ENABLED=false)', 'error')
    else:
        flash('Email could not be sent. Please check the org SMTP settings.',
              'error')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/download/<int:attachment_id>')
@login_required
def download_attachment(attachment_id):
    attachment = Attachment.query.get_or_404(attachment_id)
    case = _load_case(attachment.case_id)
    if not can_view_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    if attachment.deleted_at is not None:
        flash('This attachment has been removed')
        return redirect(url_for('cases.view_case', case_id=case.id))
    return send_file(attachment.filepath, as_attachment=True,
                     download_name=attachment.filename,
                     mimetype=attachment.content_type or 'application/octet-stream')


@cases_bp.route('/case/<int:case_id>/attachment/<int:attachment_id>/delete',
                methods=['POST'])
@login_required
def delete_attachment(case_id, attachment_id):
    """L5: owner/staff removal keeps an audit trail and defers file deletion."""
    case = _load_case(case_id)
    if not can_view_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    attachment = Attachment.query.filter_by(
        id=attachment_id, case_id=case_id).first_or_404()
    if attachment.deleted_at is None:
        attachment.deleted_at = datetime.utcnow()
        db.session.commit()
        log_audit('case_attachment_delete', target_type='Case',
                  target_id=case_id,
                  details=f'filename="{attachment.filename}" '
                          f'attachment_id={attachment_id} '
                          f'by={current_user.username}')
        flash('Attachment removed')
    else:
        flash('Attachment was already removed')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/api/cases')
@login_required
def api_cases():
    """L2: paginated JSON view of the cases the caller may see.

    Query parameters: ``q`` (title/description substring), ``status`` (exact),
    ``page`` (1-based), ``per_page`` (1-100, default 20). Staff are limited to
    their groups; other users see only cases they submitted. Soft-deleted
    cases are excluded, matching every other case list.
    """
    query = _live(Case.query)
    if current_user.is_staff:
        group_ids = user_group_ids(current_user)
        query = (query.filter(Case.assignment_group_id.in_(group_ids))
                 if group_ids else query.filter(db.false()))
    else:
        query = query.filter(Case.user_id == current_user.id)

    search = (request.args.get('q') or '').strip()
    if search:
        like = f'%{search}%'
        query = query.filter(or_(Case.title.ilike(like), Case.description.ilike(like)))
    status = (request.args.get('status') or '').strip()
    if status:
        query = query.filter(Case.status == status)

    page = max(1, request.args.get('page', 1, type=int) or 1)
    per_page = min(100, max(1, request.args.get('per_page', 20, type=int) or 20))
    result = query.order_by(Case.created_date.desc()).paginate(
        page=page, per_page=per_page, error_out=False)

    return jsonify({
        'page': result.page,
        'per_page': result.per_page,
        'total': result.total,
        'pages': result.pages,
        'cases': [{
            'id': case.id,
            'title': case.title,
            'description': case.description,
            'created_date': case.created_date.isoformat() if case.created_date else None,
            'status': case.status,
            'priority': case.priority,
            'state': case.state.name if case.state else None,
            'group': case.assignment_group.name if case.assignment_group else None,
            'assigned_to': case.assigned_to.username if case.assigned_to else None,
        } for case in result.items],
    })


def _preserve_params():
    """Carry search/filter params back to the All Cases page after a POST."""
    return {k: request.args.get(k) for k in ('q', 'field', 'date_from', 'date_to')
            if request.args.get(k)}


def _apply_state_sla_effect(case, old_state_id):
    """H4: single source of truth for SLA pause/resume after a state change.

    Any state with ``pauses_sla`` set pauses the clock on entry and resumes it
    on exit. Resolved cases stop their clock entirely. The actual state name is
    recorded in the SLA event so the timeline explains why the clock moved.
    """
    dispatch_event('case.state_changed', {
        'case_id': case.id, 'from_state_id': old_state_id,
        'to_state_id': case.state_id, 'status': case.status}, case.id)
    if case.status == 'resolved':
        stop_sla(case)
        return

    pause_ids = {s.id for s in CaseState.query.filter_by(pauses_sla=True).all()}
    old_pauses = old_state_id in pause_ids
    new_pauses = case.state_id in pause_ids

    if new_pauses and not old_pauses:
        state = CaseState.query.get(case.state_id)
        pause_sla(case, reason=state.name if state else None)
    elif old_pauses and not new_pauses:
        state = CaseState.query.get(old_state_id) if old_state_id else None
        resume_sla(case, reason=f'left "{state.name}"' if state else None)


@cases_bp.route('/bulk-action', methods=['POST'])
@login_required
def bulk_action():
    """F9: apply one action (change state, assign, resolve, delete) to many
    cases at once. Per-case authorization is enforced: non-admins may only act
    on cases in their own groups, and resolve/assign carry extra constraints.
    """
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))

    case_ids = [i for i in request.form.getlist('case_ids', type=int) if i]
    action = (request.form.get('action') or '').strip()
    actions = ('change_state', 'assign', 'resolve', 'delete',
               'change_priority', 'transfer', 'unassign', 'reopen',
               'export_selected')
    if action not in actions:
        flash('Invalid action')
        return redirect(url_for('cases.all_cases', **_preserve_params()))
    if not case_ids:
        flash('No cases selected')
        return redirect(url_for('cases.all_cases', **_preserve_params()))

    group_ids = user_group_ids(current_user) if not current_user.is_admin else None

    def _authorized(case):
        return current_user.is_admin or case.assignment_group_id in group_ids

    candidates = _live(Case.query).filter(Case.id.in_(case_ids)).all()

    # M4: export the same authorized subset the user can act on, with the same
    # columns as every other CSV export.
    if action == 'export_selected':
        exportable = [c for c in candidates if _authorized(c)]
        exportable.sort(key=lambda c: c.priority_sort_key())
        log_audit('case_bulk_export', target_type='Case',
                  details=f'count={len(exportable)} by={current_user.username}')
        return _csv_response(exportable, 'selected_cases.csv')

    counts = {'applied': 0, 'not_authorized': 0, 'condition_failed': 0}
    notify_failures = 0

    if action == 'change_state':
        reason = (request.form.get('reason') or '').strip()
        new_state_id = request.form.get('state_id', type=int)
        if not reason:
            flash('A reason is required to change case state')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        if not new_state_id:
            flash('No state selected')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        target_state = CaseState.query.filter_by(
            id=new_state_id, hidden=False).first()
        if target_state is None:
            flash('Select a valid visible state', 'error')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        failed_messages = []
        for case in candidates:
            if not _authorized(case):
                counts['not_authorized'] += 1
                continue
            old_state_id = case.state_id
            # M10: same transition guard and history as the single-case edit.
            applied, message = apply_state_change(
                case, target_state.id, current_user, reason,
                audit_action='case_bulk_state',
                comment_prefix='Bulk state change')
            if not applied:
                counts['condition_failed'] += 1
                failed_messages.append(f'#{case.id}: {message}')
                continue
            _apply_state_sla_effect(case, old_state_id)
            counts['applied'] += 1
        for message in failed_messages[:5]:
            flash(message, 'error')

    elif action == 'assign':
        target_user = User.query.get(request.form.get('assigned_to', type=int)) if request.form.get('assigned_to', type=int) else None
        if not target_user or not target_user.is_staff or not target_user.is_active:
            flash('Select a valid staff assignee')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        for case in candidates:
            if not _authorized(case):
                counts['not_authorized'] += 1
                continue
            if not current_user.is_admin and not (set(group_ids) & set(g.id for g in target_user.groups)):
                counts['condition_failed'] += 1
                continue
            case.assigned_to_id = target_user.id
            stop_ola(case)
            db.session.commit()
            if not notify_user_assignment(case, target_user):
                notify_failures += 1
            log_audit('case_bulk_assign', target_type='Case', target_id=case.id,
                      details=f'assignee={target_user.username} by={current_user.username}')
            counts['applied'] += 1

    elif action == 'resolve':
        reason = (request.form.get('reason') or '').strip()
        if not reason:
            flash('A resolution reason is required')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        for case in candidates:
            if not _authorized(case):
                counts['not_authorized'] += 1
                continue
            if case.status == 'resolved' or case.assigned_to_id != current_user.id:
                counts['condition_failed'] += 1
                continue
            from app.case_lifecycle import resolve_case as resolve_case_record
            applied, delivered = resolve_case_record(
                case, current_user, reason,
                audit_action='case_bulk_resolve',
                audit_details=f'reason by={current_user.username}')
            if not applied:
                counts['condition_failed'] += 1
                continue
            if not delivered:
                notify_failures += 1
            counts['applied'] += 1

    elif action == 'delete':
        for case in candidates:
            if not _authorized(case):
                counts['not_authorized'] += 1
                continue
            case.deleted_at = datetime.utcnow()
            db.session.commit()
            log_audit('case_bulk_delete', target_type='Case', target_id=case.id,
                      details=f'name="{case.title}" by={current_user.username}')
            counts['applied'] += 1

    elif action == 'change_priority':
        reason = (request.form.get('reason') or '').strip()
        priority = (request.form.get('priority') or '').strip()
        if priority not in Case.PRIORITY_LEVELS:
            flash('Select a valid priority')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        if not reason:
            flash('A reason is required to change case priority')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        for case in candidates:
            if not _authorized(case):
                counts['not_authorized'] += 1
                continue
            case.priority = priority
            db.session.add(Comment(
                content=f'Bulk priority change to {priority} ({reason})',
                user_id=current_user.id, case_id=case.id, is_system=True))
            db.session.commit()
            log_audit('case_bulk_priority', target_type='Case', target_id=case.id,
                      details=f'priority={priority} by={current_user.username}')
            counts['applied'] += 1

    elif action == 'transfer':
        reason = (request.form.get('reason') or '').strip()
        group_id = request.form.get('group_id', type=int)
        target_group = Group.query.get(group_id) if group_id else None
        if not target_group:
            flash('Select a valid target group')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        if not current_user.is_admin and target_group.id not in group_ids:
            flash('You can only transfer cases to groups you belong to')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        if not reason:
            flash('A reason is required to transfer cases')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        for case in candidates:
            if not _authorized(case):
                counts['not_authorized'] += 1
                continue
            case.assignment_group_id = group_id
            case.assigned_to_id = None
            db.session.add(Comment(
                content=f'Bulk transfer to {target_group.name} ({reason})',
                user_id=current_user.id, case_id=case.id, is_system=True))
            db.session.commit()
            restart_ola(case)
            if not notify_group_assignment(case, event_type='transferred'):
                notify_failures += 1
            log_audit('case_bulk_transfer', target_type='Case', target_id=case.id,
                      details=f'group="{target_group.name}" by={current_user.username}')
            counts['applied'] += 1

    elif action == 'unassign':
        reason = (request.form.get('reason') or '').strip()
        if not reason:
            flash('A reason is required to unassign cases')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        for case in candidates:
            if not _authorized(case):
                counts['not_authorized'] += 1
                continue
            if case.assigned_to_id is None:
                counts['condition_failed'] += 1
                continue
            case.assigned_to_id = None
            db.session.add(Comment(
                content=f'Bulk unassign ({reason})',
                user_id=current_user.id, case_id=case.id, is_system=True))
            db.session.commit()
            start_ola(case)
            log_audit('case_bulk_unassign', target_type='Case', target_id=case.id,
                      details=f'by={current_user.username} reason="{reason}"')
            counts['applied'] += 1

    elif action == 'reopen':
        reason = (request.form.get('reason') or '').strip()
        if not reason:
            flash('A reason is required to reopen cases')
            return redirect(url_for('cases.all_cases', **_preserve_params()))
        for case in candidates:
            if not _authorized(case):
                counts['not_authorized'] += 1
                continue
            if case.status != 'resolved':
                counts['condition_failed'] += 1
                continue
            _perform_reopen(case, reason, current_user)
            counts['applied'] += 1

    if counts['applied']:
        flash(f'Applied "{action}" to {counts["applied"]} case(s)')
    if counts['not_authorized']:
        flash(f'{counts["not_authorized"]} case(s) skipped (not in your groups)')
    if counts['condition_failed']:
        flash(f'{counts["condition_failed"]} case(s) skipped (did not meet action conditions)')
    if notify_failures:
        flash(f'{notify_failures} notification email(s) could not be sent (SMTP error).', 'error')
    return redirect(url_for('cases.all_cases', **_preserve_params()))


@cases_bp.route('/case/<int:case_id>/restore', methods=['POST'])
@login_required
def restore_case(case_id):
    """F5: undo a soft-delete (admin only)."""
    if not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    case = Case.query.get_or_404(case_id)
    if case.deleted_at is None:
        flash('Case is not deleted')
        return redirect(url_for('cases.all_cases'))
    case.deleted_at = None
    db.session.commit()
    log_audit('case_restore', target_type='Case', target_id=case.id,
              details=f'name="{case.title}" by={current_user.username}')
    flash('Case restored')
    return redirect(url_for('cases.all_cases'))


@cases_bp.route('/admin/cases/deleted')
@login_required
def list_deleted_cases():
    """F5: admin view of soft-deleted cases with restore options."""
    if not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    cases = Case.query.filter(Case.deleted_at.isnot(None)) \
        .order_by(Case.deleted_at.desc()).all()
    days = _retention_days()
    eligible = expired_cases(days)
    cutoff = datetime.utcnow() - timedelta(days=days) if days else None
    return render_template('admin/cases_deleted.html', cases=cases,
                           retention_days=days, cutoff=cutoff,
                           eligible=eligible)


@cases_bp.route('/admin/cases/purge', methods=['POST'])
@login_required
def purge_cases_route():
    """F5/M8: hard-delete expired cases after an explicit typed confirmation."""
    if not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    if (request.form.get('confirmation') or '').strip().upper() != 'PURGE':
        flash('Type PURGE to confirm the permanent deletion', 'error')
        return redirect(url_for('cases.list_deleted_cases'))
    kept = purge_expired_cases(actor_name=current_user.username)
    cleaned = purge_deleted_attachments()
    flash(f'Purged {kept} expired deleted case(s) and {cleaned} removed attachment(s)')
    return redirect(url_for('cases.list_deleted_cases'))


def _import_plan(rows):
    """M2: dry-run every row; no writes, so the same plan powers preview/import."""
    plan = []
    seen = []  # earlier rows in this file (not yet committed) for intra-file dupes
    for idx, row in enumerate(rows, start=2):  # line 2 (header is line 1)
        title = (row.get('Title') or '').strip()
        description = (row.get('Description') or '').strip()
        if not title or not description:
            plan.append({'line': idx, 'title': title or '(untitled)',
                         'action': 'skip', 'detail': 'Title and Description are required'})
            continue

        fields, problems = _parse_import_fields(row)
        if problems:
            plan.append({'line': idx, 'title': title, 'action': 'skip',
                         'detail': '; '.join(problems)})
            continue

        # N1: items must already exist in the catalogue; never create inventory
        # implicitly from a CSV value (the owning workgroup would be unknown).
        inventory_name = (row.get('Inventory Item') or '').strip()
        inventory_item = _resolve_inventory_item(inventory_name)
        if inventory_name and inventory_item is None:
            plan.append({'line': idx, 'title': title, 'action': 'skip',
                         'detail': f'inventory item "{inventory_name}" not found'})
            continue

        dup = _find_duplicate_case(title, description)
        if dup is not None:
            plan.append({'line': idx, 'title': title, 'action': 'skip',
                         'detail': f'near-duplicate of existing case #{dup.id} '
                                   f'("{dup.title}")'})
            continue
        n_title, n_desc = _norm_text(title), _norm_text(description)
        previous = next((s for s in seen if (
            (n_title and _looks_duplicate(n_title, s['title'],
                                          _F6_TITLE_RATIO, _F6_TITLE_JACCARD)) or
            (n_desc and s['desc'] and _looks_duplicate(
                n_desc, s['desc'], _F6_DESC_RATIO, _F6_DESC_JACCARD)))), None)
        if previous:
            plan.append({'line': idx, 'title': title, 'action': 'skip',
                         'detail': f'near-duplicate of line {previous["line"]} '
                                   f'in this import'})
            continue
        submitter = _resolve_user(row.get('Submitted By'))
        if submitter is None:
            plan.append({'line': idx, 'title': title, 'action': 'skip',
                         'detail': f'submitter "{row.get("Submitted By")}" not found'})
            continue
        assignee_name = (row.get('Assigned To') or '').strip()
        if assignee_name and _resolve_user(assignee_name, staff_only=True) is None:
            plan.append({'line': idx, 'title': title, 'action': 'skip',
                         'detail': f'assignee "{assignee_name}" not found or not active staff'})
            continue
        seen.append({'line': idx, 'title': n_title, 'desc': n_desc})
        plan.append({'line': idx, 'title': title, 'action': 'create',
                     'detail': f'submitter={submitter.username}',
                     'row': row, 'fields': fields,
                     'submitter_id': submitter.id,
                     'inventory_item_id': (inventory_item.id
                                           if inventory_item else None)})
    return plan


def _execute_import_plan(plan, actor):
    """M2/M5: apply a previewed plan as one all-or-nothing batch.

    Reference data, cases and timer snapshots are staged in a single
    transaction; notifications and audit rows are written only after it
    commits, so a failed row cannot leave a partially imported batch behind.
    """
    created, skipped, errors = 0, 0, []
    pending = []
    try:
        for item in plan:
            if item['action'] != 'create':
                skipped += 1
                errors.append(f'Line {item["line"]}: {item["detail"]} — skipped')
                continue
            row = item['row']
            fields = item.get('fields') or _parse_import_fields(row)[0]
            title, description = item['title'], (row.get('Description') or '').strip()
            submitter = User.query.get(item['submitter_id'])
            if submitter is None:
                skipped += 1
                errors.append(f'Line {item["line"]}: submitter no longer exists — skipped')
                continue

            # Case.case_type / Case.category are name columns; resolve-or-create
            # returns the stored name (creating the reference if missing).
            case_type = _resolve_or_create_type(row.get('Type'))
            category = _resolve_or_create_category(row.get('Category'))
            group = _resolve_or_create_group(row.get('Group'))
            state = _resolve_or_create_state(row.get('State'))
            assignee = _resolve_user(row.get('Assigned To'), staff_only=True)
            status = fields['status']

            started_at = fields.get('created_date') or datetime.utcnow()
            resolved_at = fields.get('resolved_date')
            if status == 'resolved' and resolved_at is None:
                # A resolved row must never keep an active SLA/OLA clock.
                resolved_at = started_at if fields.get('created_date') else datetime.utcnow()
            case = Case(
                title=title,
                description=description,
                user_id=submitter.id,
                assigned_to_id=assignee.id if assignee else None,
                submitted_for=(row.get('Submitted For') or '').strip() or None,
                submitted_for_email=fields.get('submitted_for_email'),
                case_type=case_type,
                category=category,
                state_id=state.id if state else None,
                assignment_group_id=group.id if group else None,
                status=status,
                created_date=started_at,
                resolved_date=resolved_at if status == 'resolved' else None,
                priority=fields['priority'],
                sla_status=fields['sla_status'],
                ola_status=fields['ola_status'],
                sla_total_paused_seconds=fields['sla_total_paused_seconds'],
                inventory_item_id=item.get('inventory_item_id'),
            )
            db.session.add(case)
            db.session.flush()
            # H6: explicit CSV assignments win; routing rules only fill blanks.
            if group is None or assignee is None:
                apply_routing(case, overwrite=False, actor=None, audit=False)
                group = (Group.query.get(case.assignment_group_id)
                         if case.assignment_group_id else None)
                assignee = (User.query.get(case.assigned_to_id)
                            if case.assigned_to_id else None)

            if status != 'resolved':
                now = datetime.utcnow()
                type_row = (CaseType.query.filter_by(name=case_type).first()
                            if case_type else None)
                if fields['restore_timers']:
                    # Export round-trip: restore the exported counters and
                    # anchor the clocks at the original creation date.
                    case.sla_status = fields['sla_status']
                    case.ola_status = fields['ola_status']
                    case.sla_total_paused_seconds = fields['sla_total_paused_seconds']
                    if type_row and case.sla_started_at is None:
                        case.sla_started_at = started_at
                        case.sla_target_hours_snapshot = type_row.sla_hours
                        case.target_set_at = started_at
                    if group and assignee is None and case.ola_started_at is None:
                        case.ola_started_at = started_at
                        case.ola_group_id = group.id
                        case.ola_target_hours_snapshot = group.ola_hours
                        case.target_set_at = started_at
                else:
                    # Plain CSV: start fresh clocks, without committing inside
                    # the batch (start_sla/start_ola own their own transactions).
                    if type_row:
                        case.sla_started_at = now
                        case.sla_target_hours_snapshot = type_row.sla_hours
                        case.target_set_at = now
                        db.session.add(SLAEvent(
                            case_id=case.id, event_type='sla_started',
                            details=f'SLA timer started by import for "{case_type}"',
                            timestamp=now))
                    if group:
                        case.ola_started_at = now
                        case.ola_group_id = group.id
                        case.ola_target_hours_snapshot = group.ola_hours
                        case.target_set_at = now
                        db.session.add(OLAEvent(
                            case_id=case.id, event_type='group_assigned',
                            group_id=group.id, group_name=group.name,
                            details='OLA timer started by import', timestamp=now))

            pending.append((case.id, title, case_type, assignee, group))
            created += 1
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        total = sum(1 for i in plan if i['action'] == 'create')
        return 0, total, [f'Import failed and was rolled back: {exc}']

    # M5: notifications commit individually, so they run after the batch.
    for case_id, title, case_type, assignee, group in pending:
        case = Case.query.get(case_id)
        if assignee:
            create_notification(
                case, assignee, 'import_assigned',
                f'Case #{case_id} assigned to you by import',
                f'"{title}" was imported and assigned to you.')
        if group and group.manager:
            create_notification(
                case, group.manager, 'import_assigned',
                f'Case #{case_id} imported for {group.name}',
                f'"{title}" was imported into your group.')
    log_audit('case_import_batch', target_type='Case',
              details=f'created={created} skipped={skipped} by={actor.username}')
    return created, skipped, errors


def _uploaded_csv_text():
    """Read/validate the uploaded CSV, returning None after flashing an error."""
    if 'file' not in request.files:
        flash('No file selected')
        return None
    file = request.files['file']
    if file.filename == '':
        flash('No file selected')
        return None
    if not file.filename.endswith('.csv'):
        flash('Only CSV files are accepted')
        return None
    try:
        return file.read().decode('utf-8-sig')
    except UnicodeDecodeError:
        flash('The CSV file must use UTF-8 encoding', 'error')
        return None


@cases_bp.route('/admin/cases/import', methods=['GET', 'POST'])
@login_required
def import_cases():
    """F9/M2: import cases from CSV with a dry-run report before committing."""
    if not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))

    if request.method == 'GET':
        return render_template('admin/import_cases.html')

    if request.form.get('confirm_import'):
        try:
            text = base64.b64decode(
                request.form.get('import_text', '').encode()).decode('utf-8')
        except Exception:
            text = ''
        if not text:
            flash('Import preview expired; upload the CSV again', 'error')
            return redirect(url_for('cases.import_cases'))
    else:
        text = _uploaded_csv_text()
        if text is None:
            return redirect(url_for('cases.import_cases'))

    plan = _import_plan(_import_rows(text))
    if request.form.get('preview'):
        return render_template(
            'admin/import_preview.html', plan=plan,
            encoded=base64.b64encode(text.encode()).decode('utf-8'),
            create_count=sum(1 for p in plan if p['action'] == 'create'),
            skip_count=sum(1 for p in plan if p['action'] == 'skip'))

    created, skipped, errors = _execute_import_plan(plan, current_user)
    flash(f'Imported {created} case(s); skipped {skipped}. '
          f'The batch is all-or-nothing — no partial cases were committed.')
    for err in errors[:20]:
        flash(err, 'error')
    if len(errors) > 20:
        flash(f'{len(errors) - 20} more error(s). Preview the same file to '
              f'download the complete error CSV.', 'error')
    return redirect(url_for('cases.all_cases'))


@cases_bp.route('/admin/cases/import/template')
@login_required
def import_template():
    """M5: a downloadable header + example row in the export-compatible shape."""
    if not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    rows = [
        CASE_CSV_HEADER,
        ['', 'Example case', 'What happened and what is needed', 'alice',
         'customer', 'customer@example.com', 'bob', 'Support', 'New', 'open',
         'Technical', 'Software', '2026-01-15 09:30:00', '', 'P3', '',
         '', '0', '', '', ''],
    ]
    return Response(csv_text(rows), content_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':
                             'attachment; filename=case_import_template.csv'})


@cases_bp.route('/admin/cases/import/errors', methods=['POST'])
@login_required
def import_errors():
    """M5: export the full preview validation report (not just the first 20)."""
    if not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    try:
        text = base64.b64decode(
            request.form.get('import_text', '').encode()).decode('utf-8')
    except Exception:
        text = ''
    plan = _import_plan(_import_rows(text)) if text else []
    rows = [['Line', 'Title', 'Result', 'Details']]
    rows.extend([p['line'], p['title'], p['action'], p['detail']] for p in plan)
    if len(rows) == 1:
        rows.append(['', '', 'error', 'No CSV data was supplied'])
    return csv_response(rows, 'case_import_errors.csv')


def _resolve_user(value, *, staff_only=False):
    if not value or not value.strip():
        return None
    query = User.query.filter(db.or_(
        User.username.ilike(value.strip()),
        User.email.ilike(value.strip()),
    ))
    if staff_only:
        query = query.filter(User.is_staff == True, User.is_active.is_(True))
    return query.first()


def _resolve_or_create_type(name):
    if not name or not name.strip():
        return None
    ct = CaseType.query.filter_by(name=name.strip()).first()
    if not ct:
        ct = CaseType(name=name.strip(), sort_order=CaseType.query.count())
        db.session.add(ct)
        # M5: the import batch owns the transaction; do not commit per row.
        db.session.flush()
    return ct.name


def _resolve_or_create_category(name):
    if not name or not name.strip():
        return None
    cat = CaseCategory.query.filter_by(name=name.strip()).first()
    if not cat:
        cat = CaseCategory(name=name.strip(), sort_order=CaseCategory.query.count())
        db.session.add(cat)
        db.session.flush()
    return cat.name


def _resolve_or_create_state(name):
    if not name or not name.strip():
        return None
    state = CaseState.query.filter_by(name=name.strip()).first()
    if not state:
        state = CaseState(name=name.strip(), sort_order=CaseState.query.count())
        db.session.add(state)
        db.session.flush()
    return state


def _resolve_or_create_group(name):
    if not name or not name.strip():
        return None
    group = Group.query.filter_by(name=name.strip()).first()
    if not group:
        group = Group(name=name.strip())
        db.session.add(group)
        db.session.flush()
    return group


def _resolve_inventory_item(name):
    """N1: inventory names are unique, so an import can resolve them directly."""
    value = (name or '').strip()
    if not value:
        return None
    return InventoryItem.query.filter(
        InventoryItem.name.ilike(value)).first()


@cases_bp.route('/cases/saved-views', methods=['POST'])
@login_required
def create_saved_view():
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    name = (request.form.get('name') or '').strip()[:100]
    if not name:
        flash('Enter a name for the saved view')
        return redirect(url_for('cases.all_cases'))
    view = SavedView(
        user_id=current_user.id, name=name,
        query_string=(request.form.get('query_string') or '')[:2000],
        is_shared=bool(request.form.get('is_shared')))
    db.session.add(view)
    db.session.commit()
    log_audit('saved_view_create', target_type='SavedView', target_id=view.id,
              details=f'name="{name}"')
    flash('View saved')
    return redirect(url_for('cases.all_cases', **request.args.to_dict(flat=True)))


@cases_bp.route('/cases/saved-views/<int:view_id>/delete', methods=['POST'])
@login_required
def delete_saved_view(view_id):
    view = SavedView.query.get_or_404(view_id)
    if view.user_id != current_user.id and not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.all_cases'))
    db.session.delete(view)
    db.session.commit()
    flash('View deleted')
    return redirect(url_for('cases.all_cases'))


@cases_bp.route('/case/<int:case_id>/tags', methods=['POST'])
@login_required
def update_case_tags(case_id):
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    case = _load_case(case_id)
    if not can_manage_case(current_user, case):
        flash('You cannot edit tags on this case')
        return redirect(url_for('cases.view_case', case_id=case_id))
    tags = []
    seen = set()
    for raw in (request.form.get('tags') or '').split(','):
        name = raw.strip()[:80]
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        tag = Tag.query.filter(func.lower(Tag.name) == name.lower()).first()
        if tag is None:
            tag = Tag(name=name)
            db.session.add(tag)
            db.session.flush()
        tags.append(tag)
        if len(tags) >= 20:
            break
    case.tags = tags
    db.session.commit()
    log_audit('case_tags', target_type='Case', target_id=case.id,
              details=f'tags="{request.form.get("tags", "")[:300]}"')
    flash('Tags updated')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/watch', methods=['POST'])
@login_required
def toggle_watch(case_id):
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    case = _load_case(case_id)
    if not can_view_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    watcher = CaseWatcher.query.filter_by(case_id=case.id,
                                          user_id=current_user.id).first()
    if watcher is None:
        db.session.add(CaseWatcher(case_id=case.id, user_id=current_user.id))
        flash('You are now watching this case')
    else:
        db.session.delete(watcher)
        flash('You stopped watching this case')
    db.session.commit()
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/clocks', methods=['POST'])
@login_required
def add_case_clock(case_id):
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    case = _load_case(case_id)
    if not can_manage_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.view_case', case_id=case_id))
    name = (request.form.get('name') or '').strip()[:100]
    if not name:
        flash('Enter a clock name')
        return redirect(url_for('cases.view_case', case_id=case_id))
    target = None
    raw_target = (request.form.get('target_hours') or '').strip()
    if raw_target:
        try:
            target = max(0.1, float(raw_target))
        except ValueError:
            flash('Target hours must be a number')
            return redirect(url_for('cases.view_case', case_id=case_id))
    clock = CaseClock(case_id=case.id, name=name, target_hours=target,
                      created_by_id=current_user.id)
    db.session.add(clock)
    db.session.commit()
    log_audit('case_clock_add', target_type='CaseClock', target_id=clock.id,
              details=f'case_id={case.id} name="{name}"')
    flash('Clock added')
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/clocks/<int:clock_id>/<action>',
                methods=['POST'])
@login_required
def update_case_clock(case_id, clock_id, action):
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    case = _load_case(case_id)
    if not can_manage_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.view_case', case_id=case_id))
    clock = CaseClock.query.filter_by(id=clock_id, case_id=case.id).first_or_404()
    now = datetime.utcnow()
    if clock.stopped_at:
        flash('This clock is stopped')
    elif action == 'pause' and clock.paused_at is None:
        clock.paused_at = now
        flash('Clock paused')
    elif action == 'resume' and clock.paused_at is not None:
        from app.business_hours import org_business_hours_elapsed
        clock.paused_seconds = (clock.paused_seconds or 0) + int(
            org_business_hours_elapsed(clock.paused_at, now) * 3600)
        clock.paused_at = None
        flash('Clock resumed')
    elif action == 'stop':
        if clock.paused_at is not None:
            from app.business_hours import org_business_hours_elapsed
            clock.paused_seconds = (clock.paused_seconds or 0) + int(
                org_business_hours_elapsed(clock.paused_at, now) * 3600)
            clock.paused_at = None
        clock.stopped_at = now
        flash('Clock stopped')
    else:
        flash('Invalid clock action')
    db.session.commit()
    return redirect(url_for('cases.view_case', case_id=case_id))


@cases_bp.route('/case/<int:case_id>/quick-update', methods=['POST'])
@login_required
def quick_customer_update(case_id):
    """Send a one-click status update to the customer and log it."""
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    case = _load_case(case_id)
    if not can_manage_case(current_user, case):
        flash('Access denied')
        return redirect(url_for('cases.view_case', case_id=case_id))
    if case.status == 'resolved':
        flash('Resolved cases cannot get a status update')
        return redirect(url_for('cases.view_case', case_id=case_id))
    kind = (request.form.get('quick_update') or '').strip()
    templates = {
        'need_info': ('We need more information',
                      'Hello, we need more information to continue with your case. '
                      'Please reply to this email with the details we asked for.'),
        'still_working': ('We are still working on your case',
                          'Hello, we are still working on your case. '
                          'We will contact you again when there is an update.'),
    }
    if kind not in templates:
        flash('Choose a quick update type')
        return redirect(url_for('cases.view_case', case_id=case_id))
    subject, body = templates[kind]
    recipient = case.submitted_for_email or (case.user.email if case.user else None)
    if not recipient:
        flash('This case has no customer email address')
        return redirect(url_for('cases.view_case', case_id=case_id))
    from app.email import send_email_result
    comment = Comment(content=body, case_id=case.id, user_id=current_user.id,
                      is_internal=False, is_system=True)
    db.session.add(comment)
    db.session.commit()
    delivered, status = send_email_result(recipient, subject, body, case_id=case.id)
    log_audit('case_quick_update', target_type='Case', target_id=case.id,
              details=f'kind={kind} recipient={recipient} status={status} '
                      f'by={current_user.username}')
    dispatch_event('case.commented', {
        'case_id': case.id, 'comment_id': comment.id,
        'author_id': current_user.id, 'quick_update': kind}, case.id)
    if delivered:
        flash('Customer update sent')
    else:
        flash(f'Update logged, but email status is {status}', 'error')
    return redirect(url_for('cases.view_case', case_id=case_id))
