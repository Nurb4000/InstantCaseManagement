import os
from datetime import datetime, timedelta
from app import db
from app.models import SLAEvent, OrgSetting, CaseState, CaseType
from app.email import notify_escalation
from app.business_hours import org_business_hours_elapsed as _org_business_hours_elapsed

YELLOW_PCT = 70
ORANGE_PCT = 80

# Safety valve (hours): an SLA pause that stays open longer than this is treated
# as stuck (e.g. the process crashed while a case was paused) and is auto-resumed
# so the SLA clock cannot freeze forever. Intentional customer-wait pauses are
# shorter than this threshold by design. Configurable via the STUCK_SLA_PAUSE_HOURS
# environment variable.
STUCK_SLA_PAUSE_HOURS = float(os.environ.get('STUCK_SLA_PAUSE_HOURS', '720'))


def get_sla_color(pct):
    if pct is None:
        return None
    if pct >= 100:
        return 'red'
    if pct >= ORANGE_PCT:
        return 'orange'
    if pct >= YELLOW_PCT:
        return 'yellow'
    return 'green'


def get_org_business_hours_elapsed(start, end):
    # Q5: business-hours math delegated to app.business_hours (month-granular).
    return _org_business_hours_elapsed(start, end)


def _live_case_type_sla_hours(case):
    """Current configuration target, including priority/customer SLA policies."""
    from app.models import SlaPolicy
    policies = SlaPolicy.query.filter_by(enabled=True).all()
    matches = [p for p in policies if p.matches(case)]
    if matches:
        best = max(matches, key=lambda p: (p.specificity(), -p.id))
        return best.hours if best.hours else 0
    if not case.case_type:
        return 0
    ct = CaseType.query.filter_by(name=case.case_type).first()
    return ct.sla_hours if ct and ct.sla_hours else 0


def _get_case_type_sla_hours(case):
    """M1: use the case's snapshot when present, else live configuration."""
    snapshot = getattr(case, 'sla_target_hours_snapshot', None)
    if snapshot is not None:
        return snapshot
    return _live_case_type_sla_hours(case)


def _snapshot_sla_target(case, when=None):
    """Freeze the target that applies from now on (timer start / type change)."""
    case.sla_target_hours_snapshot = _live_case_type_sla_hours(case)
    case.target_set_at = when or datetime.utcnow()


def _paused_business_seconds(case, now=None):
    """Business seconds lost to completed pauses plus the open pause, if any."""
    now = now or datetime.utcnow()
    paused = case.sla_total_paused_seconds or 0
    if case.sla_paused_at is not None:
        paused += get_org_business_hours_elapsed(case.sla_paused_at, now) * 3600.0
    return paused


def _sla_elapsed_hours(case, now=None):
    """Active business hours, independent of the case's resolved status."""
    if case.sla_started_at is None:
        return 0.0
    now = now or datetime.utcnow()
    total = get_org_business_hours_elapsed(case.sla_started_at, now)
    paused = _paused_business_seconds(case, now) / 3600.0
    return max(0.0, total - paused)


def get_sla_elapsed(case):
    if case.sla_started_at is None or case.status == 'resolved':
        return 0.0
    return _sla_elapsed_hours(case)


def get_sla_pct(case):
    target = _get_case_type_sla_hours(case)
    if not target:
        return None
    elapsed = get_sla_elapsed(case)
    return (elapsed / target) * 100


def get_sla_remaining_hours(case):
    """Business hours remaining until the SLA target is met.

    Returns None when there is no SLA target or the case is resolved; otherwise
    the non-negative difference between the target and elapsed business hours.
    """
    target = _get_case_type_sla_hours(case)
    if not target or case.status == 'resolved':
        return None
    return max(0.0, target - get_sla_elapsed(case))


def _log_and_notify(case, event_type, details):
    if not _log_sla_event(case, event_type, details=details):
        return
    label = event_type.replace('sla_', 'SLA ').title()
    notify_escalation(case, label, details)
    # F7: surface an in-app notification when the SLA target is actually breached.
    if event_type == 'sla_red':
        from app.email import _create_breach_notification
        from app.escalation_rules import notify_extra_levels
        from app.webhooks import dispatch_event
        _create_breach_notification(case, 'sla_breach', label, details)
        notify_extra_levels(case, get_sla_pct(case), details,
                            preference_event='sla_breach')
        dispatch_event('case.breached', {
            'case_id': case.id, 'kind': 'sla', 'details': details}, case.id)


# SLA escalation thresholds, lowest -> highest severity.
SLA_LEVELS = ('yellow', 'orange', 'red')


def _sla_details(level, pct):
    stamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    verb = {'yellow': 'approaching', 'orange': 'warning', 'red': 'breached'}[level]
    return f'SLA {verb} at {pct:.1f}% ({stamp} UTC)'


def _catch_up_events(case, color, pct):
    """Q7: backfill any missing SLA milestone events up to ``color``."""
    from app.escalation import log_threshold_catchup

    def has_event(key):
        from app.timers import cycle_has_event
        return cycle_has_event(SLAEvent, case.id, f'sla_{key}',
                               case.sla_started_at)

    def log_and_notify(key):
        _log_and_notify(case, f'sla_{key}', _sla_details(key, pct))

    log_threshold_catchup(SLA_LEVELS, color, has_event, log_and_notify)


def update_sla(case):
    if case.status == 'resolved':
        case.sla_status = None
        return None

    # B4 recovery: an SLA pause left open past the safety valve (e.g. after a
    # crash) would otherwise freeze the clock forever. Auto-resume it so SLA
    # progress can continue. Intentional customer-wait pauses are shorter than
    # STUCK_SLA_PAUSE_HOURS by design.
    if case.sla_paused_at is not None:
        paused_for = (datetime.utcnow() - case.sla_paused_at).total_seconds() / 3600.0
        if paused_for > STUCK_SLA_PAUSE_HOURS:
            resume_sla(case, reason=f'auto-resumed after stuck pause open {paused_for:.1f}h')

    pct = get_sla_pct(case)
    if pct is None:
        case.sla_status = None
        return None

    color = get_sla_color(pct)
    _catch_up_events(case, color, pct)

    case.sla_status = color
    return color


def _log_sla_event(case, event_type, details=None):
    from app.timers import log_event_once
    threshold = (event_type.startswith('sla_')
                 and event_type.split('_', 1)[1] in SLA_LEVELS)
    return log_event_once(
        SLAEvent,
        cycle_started_at=case.sla_started_at if threshold else None,
        case_id=case.id,
        event_type=event_type,
        details=details,
        timestamp=datetime.utcnow(),
    )


def start_sla(case):
    now = datetime.utcnow()
    case.sla_started_at = now
    case.sla_paused_at = None
    case.sla_total_paused_seconds = 0
    # M1: freeze the target at timer start so later config edits are inert.
    _snapshot_sla_target(case, now)
    db.session.commit()
    target = _get_case_type_sla_hours(case)
    _log_sla_event(case, 'sla_started',
                   details=f'SLA timer started for type "{case.case_type or "N/A"}" with target {target}h')


def stop_sla(case):
    if case.sla_started_at is None:
        return
    elapsed = _sla_elapsed_hours(case)
    target = _get_case_type_sla_hours(case)
    if target and elapsed > target:
        cycle_start = case.sla_started_at
        already = SLAEvent.query.filter(
            SLAEvent.case_id == case.id,
            SLAEvent.event_type == 'sla_red',
            SLAEvent.timestamp >= cycle_start,
        ).first()
        if already is None:
            _log_sla_event(
                case, 'sla_red',
                details=(f'SLA breached at resolution: {elapsed:.2f} '
                         f'business hours (target {target}h)'))
            from app.webhooks import dispatch_event
            dispatch_event('case.breached', {
                'case_id': case.id, 'kind': 'sla',
                'details': 'breached at resolution'}, case.id)
    _log_sla_event(case, 'sla_stopped',
                   details=f'SLA stopped at {elapsed:.2f} business hours (target {target}h)')
    case.sla_started_at = None
    case.sla_paused_at = None
    case.sla_total_paused_seconds = 0
    case.sla_status = None
    db.session.commit()


def pause_sla(case, reason=None):
    """Pause the SLA clock. ``reason`` names the state that caused the pause."""
    if case.sla_started_at is None or case.sla_paused_at is not None:
        return
    case.sla_paused_at = datetime.utcnow()
    case.sla_pause_reason = reason or 'Paused'
    db.session.commit()
    detail = (f'SLA paused at state change to "{reason}"' if reason
              else 'SLA paused')
    _log_sla_event(case, 'sla_paused', details=detail)
    return True


def resume_sla(case, reason=None):
    if case.sla_started_at is None or case.sla_paused_at is None:
        return
    paused_seconds = (get_org_business_hours_elapsed(
        case.sla_paused_at, datetime.utcnow()) * 3600.0)
    case.sla_total_paused_seconds = (case.sla_total_paused_seconds or 0) + int(paused_seconds)
    case.sla_paused_at = None
    case.sla_pause_reason = None
    db.session.commit()
    detail = f'SLA resumed after {paused_seconds:.0f}s of paused business time'
    if reason:
        detail += f' ({reason})'
    _log_sla_event(case, 'sla_resumed', details=detail)
    return True


def recalculate_sla(case, old_type_name=None):
    """Recalculate SLA when case type changes. Does not reset the clock."""
    old_target = _get_case_type_sla_hours(case)
    # M1: an explicit type change adopts the new target from now on.
    _snapshot_sla_target(case)
    target = _get_case_type_sla_hours(case)
    elapsed = get_sla_elapsed(case)
    pct = (elapsed / target) * 100 if target else 0
    _log_sla_event(case, 'sla_recalculated',
                   details=f'SLA recalculated: type changed from "{old_type_name or "?"}" to "{case.case_type or "N/A"}", target {old_target}h -> {target}h, elapsed {elapsed:.2f}h ({pct:.1f}%)')
