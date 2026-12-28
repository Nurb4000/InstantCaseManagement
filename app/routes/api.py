"""Token-authenticated automation API (v1) and webhook events."""
import hashlib
from datetime import datetime
from functools import wraps

from flask import Blueprint, g, jsonify, request

from app import db
from app.access import can_manage_case, can_view_case, scope_cases_for_staff
from app.audit import log_audit
from app.email import notify_comment_added, notify_group_assignment, notify_user_assignment
from app.models import (ApiToken, Case, CaseState, Comment, Group, User)
from app.ola import start_ola, stop_ola
from app.routing import apply_routing
from app.sla import start_sla
from app.state_transitions import apply_state_change
from app.webhooks import dispatch_event

api_bp = Blueprint('api', __name__, url_prefix='/api/v1')


def _error(message, status=400):
    return jsonify({'error': message}), status


def token_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        header = request.headers.get('Authorization', '')
        if not header.startswith('Bearer '):
            return _error('Missing bearer token', 401)
        raw = header.split(' ', 1)[1].strip()
        digest = hashlib.sha256(raw.encode()).hexdigest()
        token = ApiToken.query.filter_by(token_hash=digest).first()
        if token is None or token.revoked_at is not None:
            return _error('Invalid token', 401)
        user = token.user
        if user is None or not user.is_active:
            return _error('Invalid token', 401)
        token.last_used_at = datetime.utcnow()
        db.session.commit()
        g.api_token = token
        g.api_user = user
        return view(*args, **kwargs)
    return wrapped


def _case_json(case):
    return {
        'id': case.id,
        'title': case.title,
        'description': case.description,
        'status': case.status,
        'priority': case.priority,
        'case_type': case.case_type,
        'category': case.category,
        'service_tier': case.service_tier,
        'group_id': case.assignment_group_id,
        'assigned_to_id': case.assigned_to_id,
        'user_id': case.user_id,
        'created_date': case.created_date.isoformat() if case.created_date else None,
        'resolved_date': case.resolved_date.isoformat() if case.resolved_date else None,
        'tags': sorted(t.name for t in case.tags),
    }


def _scoped_query(user):
    query = Case.query.filter(Case.deleted_at.is_(None))
    if user.is_staff:
        return scope_cases_for_staff(query, user)
    return query.filter(Case.user_id == user.id)


@api_bp.route('/cases', methods=['GET'])
@token_required
def list_cases():
    user = g.api_user
    query = _scoped_query(user)
    status = request.args.get('status', '').strip()
    if status:
        query = query.filter(Case.status == status)
    group_id = request.args.get('group_id', type=int)
    if group_id:
        query = query.filter(Case.assignment_group_id == group_id)
    assignee = request.args.get('assignee_id', type=int)
    if assignee:
        query = query.filter(Case.assigned_to_id == assignee)
    try:
        limit = max(1, min(100, int(request.args.get('limit', 25))))
    except (TypeError, ValueError):
        limit = 25
    cases = query.order_by(Case.created_date.desc()).limit(limit).all()
    return jsonify({'cases': [_case_json(c) for c in cases]})


@api_bp.route('/cases', methods=['POST'])
@token_required
def create_case():
    user = g.api_user
    data = request.get_json(silent=True) or {}
    title = str(data.get('title') or '').strip()
    description = str(data.get('description') or '').strip()
    if not title or not description:
        return _error('title and description are required')
    state = CaseState.query.filter_by(name='New').first() or \
        CaseState.query.filter_by(hidden=False).order_by(CaseState.sort_order).first()
    case = Case(
        title=title[:200],
        description=description,
        user_id=user.id,
        case_type=str(data.get('case_type') or 'Other')[:100],
        category=str(data.get('category') or 'Other')[:100],
        priority=(str(data.get('priority') or 'P3').upper()[:4]),
        status='open',
        state_id=state.id if state else None,
        submitted_for=data.get('submitted_for'),
        submitted_for_email=data.get('submitted_for_email'),
        service_tier=(str(data.get('service_tier'))[:50]
                      if data.get('service_tier') else None),
    )
    db.session.add(case)
    db.session.commit()
    apply_routing(case, overwrite=True, actor=user)
    db.session.commit()
    start_sla(case)
    if case.assigned_to_id is None:
        start_ola(case)
    log_audit('api_case_create', target_type='Case', target_id=case.id,
              details=f'by={user.username}', user=user)
    if case.assignment_group and case.assigned_to_id is None:
        notify_group_assignment(case)
    dispatch_event('case.created', _case_json(case), case.id)
    return jsonify({'case': _case_json(case)}), 201


@api_bp.route('/cases/<int:case_id>/comments', methods=['POST'])
@token_required
def add_comment(case_id):
    user = g.api_user
    case = Case.query.get(case_id)
    if case is None or case.deleted_at is not None:
        return _error('Case not found', 404)
    if not can_view_case(user, case):
        return _error('Access denied', 403)
    data = request.get_json(silent=True) or {}
    content = str(data.get('content') or '').strip()
    if not content:
        return _error('content is required')
    internal = bool(data.get('is_internal'))
    if internal and not user.is_staff:
        return _error('Staff access required for internal notes', 403)
    comment = Comment(content=content, case_id=case.id, user_id=user.id,
                      is_internal=internal, is_system=False)
    db.session.add(comment)
    db.session.commit()
    if not internal:
        notify_comment_added(comment, case, user)
    log_audit('api_case_comment', target_type='Case', target_id=case.id,
              details=f'comment_id={comment.id} by={user.username}', user=user)
    dispatch_event('case.commented', {
        'case_id': case.id, 'comment_id': comment.id,
        'author_id': user.id, 'is_internal': internal}, case.id)
    return jsonify({'comment': {
        'id': comment.id, 'content': comment.content,
        'is_internal': comment.is_internal}}), 201


@api_bp.route('/cases/<int:case_id>/assign', methods=['POST'])
@token_required
def assign_case(case_id):
    user = g.api_user
    if not user.is_staff:
        return _error('Staff access required', 403)
    case = Case.query.get(case_id)
    if case is None or case.deleted_at is not None:
        return _error('Case not found', 404)
    if not can_manage_case(user, case):
        return _error('Access denied', 403)
    data = request.get_json(silent=True) or {}
    target = User.query.get(data.get('assigned_to_id'))
    if target is None or not target.is_staff or not target.is_active:
        return _error('assigned_to_id must be an active staff user')
    if not user.is_admin and not target.is_admin:
        user_groups = {grp.id for grp in user.groups}
        target_groups = {grp.id for grp in target.groups}
        if not (user_groups & target_groups):
            return _error('Assignee must share a group with you', 403)
    case.assigned_to_id = target.id
    stop_ola(case)
    db.session.commit()
    notify_user_assignment(case, target)
    log_audit('api_case_assign', target_type='Case', target_id=case.id,
              details=f'assignee={target.username} by={user.username}', user=user)
    dispatch_event('case.assigned', {
        'case_id': case.id, 'assigned_to_id': target.id}, case.id)
    return jsonify({'case': _case_json(case)})


@api_bp.route('/cases/<int:case_id>/state', methods=['POST'])
@token_required
def change_state(case_id):
    user = g.api_user
    if not user.is_staff:
        return _error('Staff access required', 403)
    case = Case.query.get(case_id)
    if case is None or case.deleted_at is not None:
        return _error('Case not found', 404)
    if not can_manage_case(user, case):
        return _error('Access denied', 403)
    data = request.get_json(silent=True) or {}
    try:
        state_id = int(data.get('state_id'))
    except (TypeError, ValueError):
        return _error('state_id is required')
    reason = str(data.get('reason') or '').strip()
    old_state_id = case.state_id
    applied, message = apply_state_change(
        case, state_id, user, reason, audit_action='api_case_state',
        comment_prefix='API state change')
    if not applied:
        return _error(message)
    from app.routes.cases import _apply_state_sla_effect
    _apply_state_sla_effect(case, old_state_id)
    dispatch_event('case.state_changed', {
        'case_id': case.id, 'from_state_id': old_state_id,
        'to_state_id': state_id}, case.id)
    return jsonify({'case': _case_json(case)})


@api_bp.route('/cases/<int:case_id>/resolve', methods=['POST'])
@token_required
def resolve_case(case_id):
    user = g.api_user
    if not user.is_staff:
        return _error('Staff access required', 403)
    case = Case.query.get(case_id)
    if case is None or case.deleted_at is not None:
        return _error('Case not found', 404)
    if not can_manage_case(user, case):
        return _error('Access denied', 403)
    data = request.get_json(silent=True) or {}
    reason = str(data.get('reason') or '').strip()
    if not reason:
        return _error('reason is required')
    if case.assigned_to_id != user.id and not user.is_admin:
        return _error('Only the assigned staff member can resolve this case', 403)
    from app.case_lifecycle import resolve_case as resolve_record
    applied, delivered = resolve_record(
        case, user, reason, audit_action='api_case_resolve')
    if not applied:
        return _error('Case is already resolved', 409)
    return jsonify({'case': _case_json(case), 'email_delivered': delivered})


@api_bp.route('/cases/<int:case_id>', methods=['GET'])
@token_required
def get_case(case_id):
    user = g.api_user
    case = Case.query.get(case_id)
    if case is None or case.deleted_at is not None:
        return _error('Case not found', 404)
    if not can_view_case(user, case):
        return _error('Access denied', 403)
    return jsonify({'case': _case_json(case)})
