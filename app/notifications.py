"""F7/M3: single entry point for creating in-app notifications.

Keeping notification writes in one place lets every workflow (assignment,
breach, comment, resolution, state change, reopen, import) record the same
structured event without repeating commit/rollback handling.
"""
from app import db
from app.models import Notification

EVENT_TYPES = (
    'assigned', 'group_assigned', 'import_assigned',
    'sla_breach', 'ola_breach',
    'comment', 'resolved', 'reopened', 'transferred', 'state_changed', 'merged',
)
EVENT_LABELS = {
    'assigned': 'Case assigned',
    'group_assigned': 'Group assignment',
    'import_assigned': 'Imported assignment',
    'sla_breach': 'SLA breach',
    'ola_breach': 'OLA breach',
    'comment': 'Comment',
    'resolved': 'Resolved',
    'reopened': 'Reopened',
    'transferred': 'Transferred',
    'state_changed': 'State changed',
    'merged': 'Duplicate merged',
}


def _event_allowed(user, event_type):
    prefs = getattr(user, 'notify_events', None)
    if not prefs:  # NULL means all event types
        return True
    allowed = {p.strip() for p in prefs.split(',') if p.strip()}
    return event_type in allowed


def wants_in_app(user, event_type):
    """M3: per-user channel + event preferences for the notification center."""
    if not user:
        return False
    return bool(getattr(user, 'notify_in_app', True)) and _event_allowed(user, event_type)


def wants_email(user, event_type=None):
    """M3: per-user email opt-out (event filtering applies when supplied)."""
    if not user:
        return False
    return bool(getattr(user, 'notify_email', True)) and (
        event_type is None or _event_allowed(user, event_type))


def create_notification(case, recipient, event_type, title, body=''):
    """Record an in-app notification and return whether it was committed.

    Notification failures must never break the workflow that triggered them,
    so this mirrors ``log_audit``: swallow errors and roll back quietly.
    """
    if not wants_in_app(recipient, event_type) or not getattr(recipient, 'id', None):
        return False
    try:
        db.session.add(Notification(
            recipient_id=recipient.id,
            case_id=case.id if case else None,
            event_type=event_type,
            title=title,
            body=body or '',
        ))
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False
