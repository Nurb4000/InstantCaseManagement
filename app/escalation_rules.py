"""Extra escalation matrix recipients for breached timer thresholds."""
from app import db
from app.models import EscalationRule, User
from app.notifications import create_notification


def recipients_for_role(case, role):
    if role == 'assignee':
        return [case.assigned_to] if case.assigned_to else []
    if role == 'admin':
        return User.query.filter_by(is_admin=True, is_active=True).all()
    if role == 'group_members':
        group = case.assignment_group
        return [u for u in group.users if u.is_staff and u.is_active] if group else []
    group = case.assignment_group
    if group and group.manager and group.manager.is_active:
        return [group.manager]
    # No group manager to notify: fall back to active admins.
    return User.query.filter_by(is_admin=True, is_active=True).all()


def notify_extra_levels(case, pct, details, *, preference_event=None):
    """Notify matrix recipients whose threshold is at or below ``pct``."""
    if pct is None:
        return 0
    from app.email import _notify_user
    rules = (EscalationRule.query.filter_by(enabled=True)
             .order_by(EscalationRule.threshold_pct.asc()).all())
    notified = 0
    for rule in rules:
        if pct < rule.threshold_pct:
            continue
        for recipient in recipients_for_role(case, rule.recipient_role):
            if not recipient or not getattr(recipient, 'id', None):
                continue
            label = f'Escalation: {rule.name}'
            title = f'Case #{case.id} {label.lower()}'
            body = f'"{case.title}" reached {pct:.1f}%: {details or ""}'
            create_notification(case, recipient, preference_event or 'sla_breach',
                                title, body)
            _notify_user(
                recipient,
                f'[Case #{case.id}] {label}',
                (f'{title}\n\nType: {case.case_type or "N/A"}\n'
                 f'Status: {case.status}\nDetails: {details or "N/A"}'),
                case_id=case.id,
                event_type=preference_event or 'sla_breach',
            )
            notified += 1
    return notified
