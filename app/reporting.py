"""Shared reporting helpers: definitions, date comparisons and trends."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from math import ceil, floor

from app.business_hours import _as_utc_naive, _zone
from app.models import Case, OrgSetting

METRIC_DEFINITIONS = [
    ('Total cases', 'Cases that match the selected filters and date range.'),
    ('Resolved cases', 'Cases with status resolved in the selected period.'),
    ('SLA compliance', 'Resolved cases with an SLA target that did not breach, divided by all resolved cases with an SLA target.'),
    ('First response', 'Business hours from case creation to the first public staff comment (system notes and internal notes are excluded).'),
    ('Resolution time', 'Business hours from case creation to resolution, measured with organization business hours and holidays.'),
    ('Breached', 'Cases with a recorded SLA red event or live elapsed time at or above the case SLA target.'),
    ('As of', 'Shows only cases created on or before the end of the selected date.'),
]


def report_bucket_label(dt, granularity):
    if dt is None:
        return None
    org = OrgSetting.get()
    local = _as_utc_naive(dt).replace(tzinfo=timezone.utc).astimezone(
        _zone(org.business_timezone if org else 'UTC'))
    if granularity == 'daily':
        return local.strftime('%Y-%m-%d')
    if granularity == 'weekly':
        iso = local.isocalendar()
        return f'{iso[0]}-W{iso[1]:02d}'
    return local.strftime('%Y-%m')


def parse_date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d')
    except (TypeError, ValueError):
        return None


def previous_period_args(args):
    """Return filter args shifted back by one matching date window."""
    start = parse_date(args.get('date_from', ''))
    end = parse_date(args.get('date_to', ''))
    if end is None:
        return None
    if start is None:
        start = end
    days = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    previous = dict(args)
    previous['date_from'] = prev_start.strftime('%Y-%m-%d')
    previous['date_to'] = prev_end.strftime('%Y-%m-%d')
    previous.pop('as_of', None)
    return previous


def apply_as_of(query, as_of):
    end = parse_date(as_of)
    if end is None:
        return query
    return query.filter(Case.created_date < end + timedelta(days=1))


def trend_series(cases, granularity):
    """Created and resolved counts per time bucket for trend tables."""
    created, resolved = Counter(), Counter()
    for case in cases:
        c_label = report_bucket_label(case.created_date, granularity)
        if c_label:
            created[c_label] += 1
        if case.status == 'resolved' and case.resolved_date:
            r_label = report_bucket_label(case.resolved_date, granularity)
            if r_label:
                resolved[r_label] += 1
    labels = sorted(set(created) | set(resolved))
    return [{'label': label, 'created': created[label],
             'resolved': resolved[label]} for label in labels]


def metric_deltas(current, previous):
    """Compare headline metrics with the previous period."""
    if not previous:
        return None
    rows = []
    for key, label, unit in (
        ('total', 'Total cases', ''),
        ('resolved', 'Resolved cases', ''),
        ('breached_count', 'Breached cases', ''),
        ('compliance_rate', 'SLA compliance', '%'),
        ('avg_response', 'Avg first response', 'h'),
        ('avg_resolve', 'Avg resolution time', 'h'),
    ):
        cur, prev = current.get(key), previous.get(key)
        if cur is None or prev is None:
            delta = None
        else:
            delta = cur - prev
        rows.append({'key': key, 'label': label, 'current': cur,
                     'previous': prev, 'delta': delta, 'unit': unit})
    return rows
