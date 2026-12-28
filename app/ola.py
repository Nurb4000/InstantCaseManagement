from datetime import datetime
from app import db
from app.models import OLAEvent, Group
from app.email import notify_escalation
from app.business_hours import group_business_hours_elapsed as _group_business_hours_elapsed


def _get_thresholds(group, target_hours=None):
    # M1: a case's frozen target takes precedence over live group settings.
    red = target_hours if target_hours else (
        group.ola_hours if group and group.ola_hours else 2.0)
    yellow = red * 0.7
    orange = red * 0.8
    return yellow, orange, red


def get_ola_color(elapsed_hours, group=None, target_hours=None):
    if elapsed_hours is None:
        return None
    yellow, orange, red = _get_thresholds(group, target_hours)
    if elapsed_hours >= red:
        return 'red'
    if elapsed_hours >= orange:
        return 'orange'
    if elapsed_hours >= yellow:
        return 'yellow'
    return 'green'


def get_business_hours_elapsed(start, now, group):
    # Q5: business-hours math delegated to app.business_hours (month-granular).
    return _group_business_hours_elapsed(start, now, group)


def _get_ola_group(case):
    if case.ola_group_id:
        return Group.query.get(case.ola_group_id)
    return case.assignment_group


def _get_ola_target_hours(case):
    """M1: frozen target for this case, falling back to live group config."""
    snapshot = getattr(case, 'ola_target_hours_snapshot', None)
    if snapshot is not None:
        return snapshot
    group = _get_ola_group(case)
    return group.ola_hours if group and group.ola_hours else None


def _snapshot_ola_target(case, when=None):
    """Freeze the group's current OLA target (timer start/restart)."""
    group = case.assignment_group
    case.ola_target_hours_snapshot = group.ola_hours if group else None
    case.target_set_at = when or datetime.utcnow()


def _ola_elapsed(case):
    return get_business_hours_elapsed(case.ola_started_at, datetime.utcnow(), _get_ola_group(case))


def _ola_log_and_notify(case, event_type, details):
    if not _log_event(case, event_type, details=details):
        return
    label = event_type.replace('ola_', 'OLA ').title()
    notify_escalation(case, label, details)
    # F7: surface an in-app notification when the OLA target is actually breached.
    if event_type == 'ola_red':
        from app.email import _create_breach_notification
        from app.webhooks import dispatch_event
        _create_breach_notification(case, 'ola_breach', label, details)
        dispatch_event('case.breached', {
            'case_id': case.id, 'kind': 'ola', 'details': details}, case.id)


# OLA escalation thresholds, lowest -> highest severity.
OLA_LEVELS = ('yellow', 'orange', 'red')


def _ola_details(level, elapsed):
    stamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    verb = {'yellow': 'approaching', 'orange': 'warning', 'red': 'breached'}[level]
    return f'OLA {verb} at {elapsed:.2f} business hours ({stamp} UTC)'


def _catch_up_events(case, color, elapsed):
    """Q7: backfill any missing OLA milestone events up to ``color``."""
    from app.escalation import log_threshold_catchup

    def has_event(key):
        from app.timers import cycle_has_event
        return cycle_has_event(OLAEvent, case.id, f'ola_{key}',
                               case.ola_started_at)

    def log_and_notify(key):
        _ola_log_and_notify(case, f'ola_{key}', _ola_details(key, elapsed))

    log_threshold_catchup(OLA_LEVELS, color, has_event, log_and_notify)


def update_ola(case):
    if case.ola_started_at is None or case.status == 'resolved' or case.assigned_to_id is not None:
        case.ola_status = None
        return None

    elapsed = _ola_elapsed(case)
    group = _get_ola_group(case)
    color = get_ola_color(elapsed, group=group,
                          target_hours=getattr(case, 'ola_target_hours_snapshot', None))
    _catch_up_events(case, color, elapsed)

    case.ola_status = color
    return color


def _log_event(case, event_type, group_name=None, details=None):
    from app.timers import log_event_once
    threshold = (event_type.startswith('ola_')
                 and event_type.split('_', 1)[1] in OLA_LEVELS)
    return log_event_once(
        OLAEvent,
        cycle_started_at=case.ola_started_at if threshold else None,
        case_id=case.id,
        event_type=event_type,
        group_id=case.ola_group_id if group_name is None else None,
        group_name=group_name or (case.assignment_group.name if case.assignment_group else None),
        details=details,
        timestamp=datetime.utcnow(),
    )


def start_ola(case):
    case.ola_started_at = datetime.utcnow()
    case.ola_group_id = case.assignment_group_id
    # M1: freeze the group target when the clock starts.
    _snapshot_ola_target(case, case.ola_started_at)
    db.session.commit()
    _log_event(case, 'group_assigned',
               group_name=case.assignment_group.name if case.assignment_group else None,
               details=f'OLA timer started for group "{case.assignment_group.name if case.assignment_group else "N/A"}"')


def stop_ola(case):
    if case.ola_started_at is None:
        return
    elapsed = _ola_elapsed(case)
    _log_event(case, 'ola_stopped',
               group_name=case.assignment_group.name if case.assignment_group else None,
               details=f'OLA stopped at {elapsed:.2f} business hours, assigned to user {case.assigned_to.username if case.assigned_to else "N/A"}')
    case.ola_started_at = None
    case.ola_group_id = None
    case.ola_status = None
    db.session.commit()


def restart_ola(case):
    if case.ola_started_at is not None:
        elapsed = _ola_elapsed(case)
        _log_event(case, 'ola_restarted',
                   group_name=case.assignment_group.name if case.assignment_group else None,
                   details=f'OLA restarted after {elapsed:.2f} business hours, new group "{case.assignment_group.name if case.assignment_group else "N/A"}"')
    case.ola_started_at = datetime.utcnow()
    case.ola_group_id = case.assignment_group_id
    # M1: a restart re-targets the new group from now on.
    _snapshot_ola_target(case, case.ola_started_at)
    db.session.commit()


def get_ola_elapsed(case):
    if case.ola_started_at is None:
        return 0.0
    return _ola_elapsed(case)


def get_ola_remaining_hours(case):
    """Business hours remaining until the OLA target is met.

    OLA only runs while the case is unassigned and unresolved, so returns None
    once assigned or resolved. None is also returned when the group has no OLA
    target.
    """
    if case.ola_started_at is None or case.status == 'resolved' or case.assigned_to_id is not None:
        return None
    target = _get_ola_target_hours(case)
    if not target:
        return None
    return max(0.0, target - _ola_elapsed(case))
