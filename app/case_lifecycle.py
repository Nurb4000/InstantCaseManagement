"""Shared case lifecycle actions used by single-case and bulk routes."""
from datetime import datetime

from app import db
from app.audit import log_audit
from app.email import notify_resolution
from app.models import Case, Comment
from app.ola import stop_ola
from app.sla import stop_sla
from app.webhooks import dispatch_event


def resolve_case(case, actor, reason, *, audit_action='case_resolve',
                 audit_details=None):
    """Resolve one open case and return ``(applied, email_delivered)``.

    Callers keep authorization and input validation. The helper owns the
    system comment, timestamps, timer stop, audit row and resolution notice.
    """
    if case.status == 'resolved':
        return False, True
    last_comment = (Comment.query.filter_by(case_id=case.id)
                    .order_by(Comment.created_date.desc()).first())
    db.session.add(Comment(
        content=f'Case resolved: {reason}',
        user_id=actor.id,
        case_id=case.id,
        is_system=True,
    ))
    case.resolved_date = datetime.utcnow()
    case.status = 'resolved'
    db.session.commit()
    stop_ola(case)
    stop_sla(case)
    if audit_details is None:
        audit_details = f'by={actor.username} reason="{reason}"'
    log_audit(audit_action, target_type='Case', target_id=case.id,
              details=audit_details)
    delivered = notify_resolution(case, reason, last_comment=last_comment)
    dispatch_event('case.resolved', {
        'case_id': case.id, 'resolved_by_id': actor.id, 'reason': reason},
        case.id)
    return True, delivered
