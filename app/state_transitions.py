"""M10: guarded state changes with a structured history.

A configured rule for a from -> to pair can require a reason, restrict the
actor's role, or forbid the transition entirely. With no rule the legacy
behaviour (any visible state, with a reason) is preserved, so existing installs
are unaffected until an admin defines rules.
"""
from datetime import datetime

from sqlalchemy import or_

from app import db
from app.audit import log_audit
from app.models import CaseState, CaseStateHistory, CaseStateTransition, Comment
from app.notifications import create_notification

ROLES = ('any', 'staff', 'admin', 'assigned', 'owner')


def _state_name(state_id):
    state = CaseState.query.get(state_id) if state_id else None
    return state.name if state else 'no state'


def _rule_for(from_state_id, to_state_id):
    """Most specific matching rule wins; earlier rule id breaks ties."""
    rules = CaseStateTransition.query.filter(
        or_(CaseStateTransition.from_state_id.is_(None),
            CaseStateTransition.from_state_id == from_state_id),
        or_(CaseStateTransition.to_state_id.is_(None),
            CaseStateTransition.to_state_id == to_state_id),
    ).all()
    if not rules:
        return None
    return max(rules, key=lambda r: (
        (r.from_state_id is not None) + (r.to_state_id is not None), -r.id))


def _actor_roles(actor, case):
    roles = set()
    if actor is None or not getattr(actor, 'is_authenticated', False):
        return roles
    roles.add('any')
    if actor.is_staff:
        roles.add('staff')
    if actor.is_admin:
        roles.add('admin')
    if case.assigned_to_id == actor.id:
        roles.add('assigned')
    if case.user_id == actor.id:
        roles.add('owner')
    return roles


def validate_transition(case, new_state_id, actor, reason=''):
    """Return (allowed, message) for a requested state change."""
    if new_state_id == case.state_id:
        return True, ''
    if new_state_id is None:
        return False, 'Target state is not available'
    target_state = CaseState.query.get(new_state_id)
    if target_state is None or target_state.hidden:
        return False, 'Target state is not available'
    rule = _rule_for(case.state_id, new_state_id)
    if rule is None:
        # Legacy behaviour: any visible state is allowed, but a reason is
        # mandatory (the old edit_case/bulk route enforced this inline).
        if not (reason or '').strip():
            return False, 'A reason is required when changing the case state'
        return True, ''
    target = _state_name(new_state_id)
    if not rule.enabled:
        return False, f'Transition to "{target}" is not allowed'
    if rule.requires_reason and not (reason or '').strip():
        return False, f'A reason is required to move to "{target}"'
    allowed = {r.strip() for r in (rule.allowed_roles or '').split(',')
               if r.strip()}
    if allowed and not (allowed & _actor_roles(actor, case)):
        return False, f'Your role cannot move this case to "{target}"'
    return True, ''


def apply_state_change(case, new_state_id, actor, reason='', *,
                       audit_action='case_state_change',
                       comment_prefix='State changed'):
    """Validate, record and notify a state change.

    Returns (applied, message). Callers keep ownership of SLA pause/resume
    effects so H4's helper remains the single source of truth for timers.
    """
    allowed, message = validate_transition(case, new_state_id, actor, reason)
    if not allowed:
        return False, message
    if new_state_id == case.state_id:
        return True, ''

    old_id = case.state_id
    old_name, new_name = _state_name(old_id), _state_name(new_state_id)
    case.state_id = new_state_id
    db.session.add(CaseStateHistory(
        case_id=case.id,
        from_state_id=old_id,
        to_state_id=new_state_id,
        from_state_name=old_name,
        to_state_name=new_name,
        actor_id=getattr(actor, 'id', None),
        actor_name=getattr(actor, 'username', 'system'),
        reason=(reason or '').strip() or None,
        timestamp=datetime.utcnow(),
    ))
    detail = f'{comment_prefix}: {reason}' if (reason or '').strip() else comment_prefix
    actor_id = getattr(actor, 'id', None)
    actor_name = getattr(actor, 'username', 'system')
    if actor_id is not None:  # Comment.user_id is NOT NULL; system actors skip it.
        db.session.add(Comment(content=detail, user_id=actor_id, case_id=case.id,
                               is_system=True))
    db.session.commit()

    log_audit(audit_action, target_type='Case', target_id=case.id,
              details=(f'{old_name} -> {new_name} reason="{reason or ""}" '
                       f'by={actor_name}'))
    recipients = {r.id: r for r in (case.assigned_to, case.user) if r}
    for recipient in recipients.values():
        create_notification(
            case, recipient, 'state_changed',
            f'Case #{case.id} state changed',
            f'State moved from {old_name} to {new_name}.')
    return True, ''
