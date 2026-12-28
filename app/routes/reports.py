import csv
from collections import Counter
from datetime import datetime, timezone
from math import ceil, floor

from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

from app import db
from app.business_hours import (_as_utc_naive, _zone,
                                org_business_hours_elapsed)
from app.csv_utils import csv_response
from app.models import (Case, Comment, SLAEvent, CaseType, Group,
                        OrgSetting, User)
from app.routes.cases import _date_filter, _live
from app.access import scope_cases_for_staff, user_group_ids
from app.sla import get_sla_remaining_hours
from app import reporting

reports_bp = Blueprint('reports', __name__, url_prefix='/reports')

FILTER_KEYS = ('date_from', 'date_to', 'granularity', 'group_id', 'assignee_id',
               'case_type', 'priority', 'status', 'sla_status', 'include_deleted',
               'as_of')


def _sla_target_hours(case):
    # M1: report compliance against the target frozen for the case, not the
    # currently configured value (which may have changed after resolution).
    snapshot = getattr(case, 'sla_target_hours_snapshot', None)
    if snapshot is not None:
        return snapshot
    ct = CaseType.query.filter_by(name=case.case_type).first()
    return ct.sla_hours if ct and ct.sla_hours else 0


def _breached_case_ids(case_ids=None):
    query = db.session.query(SLAEvent.case_id).filter_by(event_type='sla_red')
    if case_ids is not None:
        query = query.filter(SLAEvent.case_id.in_(case_ids))
    ids = {row[0] for row in query.all()}
    # M3: also classify breaches from live timer math so a missed scheduler
    # event cannot hide an open case that has passed its target.
    from app.sla import _sla_elapsed_hours
    case_query = Case.query
    if case_ids is not None:
        if not case_ids:
            return ids
        case_query = case_query.filter(Case.id.in_(case_ids))
    now = datetime.utcnow()
    for case in case_query.all():
        if case.status == 'resolved' or case.sla_started_at is None:
            continue
        target = _sla_target_hours(case)
        if target > 0 and _sla_elapsed_hours(case, now) >= target:
            ids.add(case.id)
    return ids


def _bucket_label(dt, granularity):
    if dt is None:
        return None
    # Report buckets follow the organization's business timezone, not UTC.
    org = OrgSetting.get()
    local = _as_utc_naive(dt).replace(tzinfo=timezone.utc).astimezone(
        _zone(org.business_timezone if org else 'UTC'))
    if granularity == 'daily':
        return local.strftime('%Y-%m-%d')
    if granularity == 'weekly':
        iso = local.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    return local.strftime('%Y-%m')


def _volume_series(cases, granularity):
    counter = Counter()
    for c in cases:
        label = _bucket_label(c.created_date, granularity)
        if label:
            counter[label] += 1
    return [{'label': k, 'count': v} for k, v in sorted(counter.items())]


def _group_counts(cases):
    counter = Counter()
    for c in cases:
        counter[c.assignment_group.name if c.assignment_group else '(unassigned)'] += 1
    return counter


def _type_counts(cases):
    return Counter(c.case_type or '(none)' for c in cases)


def _status_counts(cases):
    return Counter((c.status or 'unknown').lower() for c in cases)


def _sla_buckets(cases, breached_ids):
    """M6: bucket both open and resolved cases with an SLA target."""
    buckets = Counter()
    for c in cases:
        target = _sla_target_hours(c)
        if target <= 0:
            buckets['no target'] += 1
            continue
        if c.id in breached_ids:
            buckets['breached'] += 1
        elif c.status == 'resolved':
            buckets['met'] += 1
        else:
            remaining = get_sla_remaining_hours(c)
            if remaining is not None and remaining <= target * 0.25:
                buckets['at risk'] += 1
            else:
                buckets['on track'] += 1
    return buckets


def _resolve_times(cases):
    """Business-hours resolution times (M6), not raw wall-clock deltas."""
    times = []
    for c in cases:
        if c.created_date and c.resolved_date:
            hours = org_business_hours_elapsed(c.created_date, c.resolved_date)
            if hours >= 0:
                times.append(hours)
    return times


def _first_response_comment(case):
    # M6: workflow comments ("Case resolved", state changes, bulk actions) and
    # internal staff notes are not a customer-facing first response. A
    # response must come from staff, not from the submitter.
    return (Comment.query
            .join(User, Comment.user_id == User.id)
            .filter(Comment.case_id == case.id,
                    Comment.is_internal.is_(False),
                    Comment.is_system.is_(False),
                    User.is_staff.is_(True))
            .order_by(Comment.created_date.asc())
            .first())


def _first_response_times(cases):
    times = []
    for c in cases:
        first = _first_response_comment(c)
        if first and c.created_date:
            hours = org_business_hours_elapsed(c.created_date, first.created_date)
            if hours >= 0:
                times.append(hours)
    return times


def _resolved_by_agent(cases):
    counter = Counter()
    for c in cases:
        if c.status == 'resolved' and c.assigned_to is not None:
            counter[c.assigned_to.username] += 1
    return counter


def _percentile(values, fraction):
    """Linear-interpolated percentile of a list of floats (None when empty)."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low, high = floor(position), ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _format_hours(hours):
    if hours is None:
        return 'N/A'
    if hours < 1:
        return f'{int(round(hours * 60))}m'
    if hours < 24:
        return f'{hours:.1f}h'
    days = hours / 24.0
    if days < 30:
        return f'{days:.1f}d'
    months = days / 30.0
    return f'{months:.1f}mo'


def _timing_rows(cases):
    """Median/p90 resolution time per group and per agent (M6)."""
    rows = []
    for dimension, label in (('group', 'Group'), ('agent', 'Agent')):
        grouped = {}
        for case in cases:
            if case.resolved_date is None or case.created_date is None:
                continue
            hours = org_business_hours_elapsed(case.created_date, case.resolved_date)
            if hours < 0:
                continue
            key = (case.assignment_group.name if case.assignment_group else '(unassigned)') \
                if dimension == 'group' else \
                (case.assigned_to.username if case.assigned_to else '(unassigned)')
            grouped.setdefault(key, []).append(hours)
        for key, values in grouped.items():
            rows.append({'dimension': label, 'label': key, 'count': len(values),
                         'median': _percentile(values, 0.5),
                         'p90': _percentile(values, 0.9)})
    return sorted(rows, key=lambda r: (r['dimension'], -r['count'], r['label']))


def _report_data(cases, granularity):
    resolved = [c for c in cases if c.status == 'resolved']
    open_cases = [c for c in cases if c.status != 'resolved']

    breach_ids = _breached_case_ids({c.id for c in cases})
    scored = [c for c in cases if _sla_target_hours(c) > 0]
    breached = [c for c in scored if c.id in breach_ids]
    buckets = _sla_buckets(scored, breach_ids)
    # Compliance is measured on finished (resolved) cases only. Open cases
    # are still counted in the open-breach and at-risk figures below.
    scored_resolved = [c for c in scored if c.status == 'resolved']
    compliant_total = len(scored_resolved)
    breached_count = len(breached)
    compliant_ok = compliant_total - sum(
        1 for c in scored_resolved if c.id in breach_ids)
    compliance_rate = (compliant_ok / compliant_total * 100) if compliant_total else None

    resolve_times = _resolve_times(resolved)
    response_times = _first_response_times(cases)

    return {
        'total': len(cases),
        'open': len(open_cases),
        'resolved': len(resolved),
        'compliant_total': compliant_total,
        'compliant_ok': compliant_ok,
        'breached_count': breached_count,
        'open_breached_count': sum(1 for c in breached if c.status != 'resolved'),
        'at_risk_count': buckets['at risk'],
        'sla_buckets': buckets,
        'compliance_rate': compliance_rate,
        'avg_resolve': sum(resolve_times) / len(resolve_times) if resolve_times else None,
        'median_resolve': _percentile(resolve_times, 0.5),
        'p90_resolve': _percentile(resolve_times, 0.9),
        'avg_response': sum(response_times) / len(response_times) if response_times else None,
        'median_response': _percentile(response_times, 0.5),
        'p90_response': _percentile(response_times, 0.9),
        'volume': _volume_series(cases, granularity),
        'by_group': _group_counts(cases),
        'by_type': _type_counts(cases),
        'by_status': _status_counts(cases),
        'by_sla_status': Counter({k: v for k, v in buckets.items() if v}),
        'resolved_by_agent': _resolved_by_agent(cases),
        'timing': _timing_rows(resolved),
        'cases': cases,
    }


def _args():
    return {key: request.args.get(key, '') for key in FILTER_KEYS}


def _filtered_query(args):
    query = Case.query if args.get('include_deleted') == '1' else _live(Case.query)
    query = scope_cases_for_staff(query, current_user)

    def _int(key):
        value = args.get(key, '')
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    group_id, assignee_id = _int('group_id'), _int('assignee_id')
    if group_id:
        query = query.filter(Case.assignment_group_id == group_id)
    if assignee_id:
        query = query.filter(Case.assigned_to_id == assignee_id)
    if args.get('assignee_id') == 'unassigned':
        query = query.filter(Case.assigned_to_id.is_(None))
    if args.get('case_type'):
        query = query.filter(Case.case_type == args['case_type'])
    if args.get('priority'):
        query = query.filter(Case.priority == args['priority'].upper())
    if args.get('status'):
        query = query.filter(Case.status == args['status'].lower())
    if args.get('sla_status'):
        bucket = args['sla_status']
        if bucket == 'breached':
            ids = _breached_case_ids()
            query = query.filter(Case.id.in_(ids))
        elif bucket in ('no target', 'met', 'at risk', 'on track'):
            # Evaluated after loading so the effective target (snapshot or
            # live CaseType) and the live clock are both honoured.
            pass
    query = _date_filter(query, args.get('date_from', ''), args.get('date_to', ''))
    return reporting.apply_as_of(query, args.get('as_of', ''))


def _filtered_cases(args):
    cases = _filtered_query(args).order_by(Case.created_date.asc()).all()
    bucket = args.get('sla_status')
    if bucket not in ('no target', 'met', 'at risk', 'on track'):
        return cases
    breach_ids = _breached_case_ids({c.id for c in cases})
    return [c for c in cases if _sla_bucket_name(c, breach_ids) == bucket]


def _sla_bucket_name(case, breach_ids):
    target = _sla_target_hours(case)
    if target <= 0:
        return 'no target'
    if case.id in breach_ids:
        return 'breached'
    if case.status == 'resolved':
        return 'met'
    remaining = get_sla_remaining_hours(case)
    return 'at risk' if remaining is not None and remaining <= target * 0.25 else 'on track'


def _drill_url(kind, label, args):
    if kind == 'sla':
        params = {'sla_bucket': label, 'resolved': '1'}
    else:
        field_map = {'group': 'group', 'type': 'type', 'status': 'status',
                     'agent': 'assigned_to'}
        params = {'q': label, 'field': field_map.get(kind, 'all'), 'resolved': '1'}
    params.update(date_from=args.get('date_from', ''), date_to=args.get('date_to', ''))
    for key in ('priority', 'case_type', 'include_deleted'):
        if args.get(key):
            params[key] = args[key]
    if kind not in ('group',) and args.get('group_id'):
        params['group_id'] = args['group_id']
    if kind not in ('agent',) and args.get('assignee_id'):
        params['assignee_id'] = args['assignee_id']
    if kind not in ('status',) and args.get('status'):
        params['status'] = args['status']
    if kind not in ('type',) and args.get('case_type'):
        params['case_type'] = args['case_type']
    return url_for('cases.all_cases', **{k: v for k, v in params.items() if v})


def _bar_items(counter, kind, args):
    items = sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))
    max_v = max((v for _, v in items), default=1) or 1
    return [{'label': k, 'count': v, 'pct': int(v / max_v * 100),
             'url': _drill_url(kind, str(k), args)} for k, v in items]


def _filter_options():
    with db.session.no_autoflush:
        if current_user.is_admin:
            groups = Group.query.order_by(Group.name).all()
        else:
            groups = Group.query.filter(
                Group.id.in_(user_group_ids(current_user) or [-1])
            ).order_by(Group.name).all()
        agents = User.query.filter(User.is_staff.is_(True),
                                   User.is_active.is_(True)).order_by(User.username).all()
        types = [row[0] for row in db.session.query(Case.case_type)
                 .filter(Case.case_type.isnot(None)).distinct().order_by(Case.case_type)]
    return groups, agents, types


@reports_bp.route('/')
@login_required
def dashboard():
    if not current_user.is_staff and not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))

    args = _args()
    granularity = args['granularity']
    if granularity not in ('daily', 'weekly', 'monthly'):
        granularity = args['granularity'] = 'monthly'

    cases = _filtered_cases(args)
    data = _report_data(cases, granularity)

    volume = data['volume']
    max_count = max((row['count'] for row in volume), default=0) or 1
    for row in volume:
        row['pct'] = int(row['count'] / max_count * 100)

    # Trend series and optional period comparison for the selected filters.
    trends = reporting.trend_series(cases, granularity)
    compare = request.args.get('compare') == '1'
    previous_data, metric_deltas = None, None
    previous_args = None
    if compare:
        previous_args = reporting.previous_period_args(args)
        if previous_args:
            previous_data = _report_data(
                _filtered_cases(previous_args), granularity)
            metric_deltas = reporting.metric_deltas(data, previous_data)

    groups, agents, types = _filter_options()
    return render_template(
        'reports/dashboard.html',
        data=data, args=args, granularity=granularity,
        by_group=_bar_items(data['by_group'], 'group', args),
        by_type=_bar_items(data['by_type'], 'type', args),
        by_status=_bar_items(data['by_status'], 'status', args),
        by_agent=_bar_items(data['resolved_by_agent'], 'agent', args),
        by_sla=_bar_items(data['by_sla_status'], 'sla', args),
        groups=groups, agents=agents, types=types,
        priorities=Case.PRIORITY_LEVELS,
        export_args={k: v for k, v in args.items() if v},
        trends=trends, compare=compare, previous_data=previous_data,
        metric_deltas=metric_deltas, previous_args=previous_args,
        as_of=args.get('as_of', ''),
        definitions=reporting.METRIC_DEFINITIONS,
        data_timestamp=datetime.utcnow(),
    )


@reports_bp.route('/export')
@login_required
def export():
    if not current_user.is_staff and not current_user.is_admin:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))

    args = _args()
    granularity = args['granularity']
    if granularity not in ('daily', 'weekly', 'monthly'):
        granularity = 'monthly'
    cases = _filtered_cases(args)
    data = _report_data(cases, granularity)

    rows = [
        ['Case-Tool Report — Reporting (F1/M6)'],
        [],
        ['Filter', 'Value'],
    ]
    rows.extend([key, value] for key, value in args.items() if value)
    rows.extend([
        [],
        ['Metric', 'Value'],
        ['Total cases', data['total']],
        ['Open cases', data['open']],
        ['Resolved cases', data['resolved']],
        ['SLA compliance rate',
         f"{data['compliance_rate']:.1f}%" if data['compliance_rate'] is not None else 'N/A'],
        ['Compliant cases', data['compliant_ok']],
        ['Breached cases', data['breached_count']],
        ['Open breached cases', data['open_breached_count']],
        ['At-risk open cases', data['at_risk_count']],
        ['Avg first response', _format_hours(data['avg_response'])],
        ['Median first response', _format_hours(data['median_response'])],
        ['p90 first response', _format_hours(data['p90_response'])],
        ['Avg resolution time', _format_hours(data['avg_resolve'])],
        ['Median resolution time', _format_hours(data['median_resolve'])],
        ['p90 resolution time', _format_hours(data['p90_resolve'])],
        [],
        ['Case volume by period', '', 'Granularity', granularity],
    ])
    rows.extend([r['label'], r['count']] for r in data['volume'])
    for heading, key in (
        ('Cases by group', 'by_group'),
        ('Cases by type', 'by_type'),
        ('Cases by status', 'by_status'),
        ('SLA buckets', 'by_sla_status'),
        ('Resolved cases by agent', 'resolved_by_agent'),
    ):
        rows.append([])
        rows.append([heading])
        rows.extend([label, count] for label, count in
                    sorted(data[key].items(), key=lambda kv: (-kv[1], str(kv[0]))))

    rows.extend([[], ['Timing by group/agent', 'Cases', 'Median', 'p90']])
    rows.extend([r['label'], r['count'], _format_hours(r['median']),
                 _format_hours(r['p90'])] for r in data['timing'])

    breach_ids = _breached_case_ids({c.id for c in cases})
    rows.extend([[], ['Case detail', 'ID', 'Title', 'Group', 'Type', 'Status',
                      'Priority', 'Assignee', 'Created', 'Resolved', 'SLA bucket',
                      'First response (h)', 'Resolution (h)']])
    for case in cases:
        first = _first_response_comment(case)
        response = (org_business_hours_elapsed(case.created_date, first.created_date)
                    if first and case.created_date else None)
        resolution = (org_business_hours_elapsed(case.created_date, case.resolved_date)
                      if case.created_date and case.resolved_date else None)
        rows.append(['', case.id, case.title,
                     case.assignment_group.name if case.assignment_group else '',
                     case.case_type or '', case.status, case.priority or '',
                     case.assigned_to.username if case.assigned_to else '',
                     case.created_date or '', case.resolved_date or '',
                     _sla_bucket_name(case, breach_ids),
                     '' if response is None else f'{response:.2f}',
                     '' if resolution is None else f'{resolution:.2f}'])

    stamp = datetime.utcnow().strftime('%Y%m%d-%H%M%S')
    return csv_response(rows, f'report-{stamp}.csv')
