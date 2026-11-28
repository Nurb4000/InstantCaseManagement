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
    'comment', 'resolved', 'reopened', 'transferred', 'state_changed',
)


def create_notification(case, recipient, event_type, title, body=''):
    """Record an in-app notification and return whether it was committed.

    Notification failures must never break the workflow that triggered them,
    so this mirrors ``log_audit``: swallow errors and roll back quietly.
    """
    if not recipient or not getattr(recipient, 'id', None):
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
