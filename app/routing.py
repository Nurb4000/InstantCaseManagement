"""H6: configurable submission routing.

Replaces the literal ``Group.query.filter_by(name='Triage')`` lookup. Rules are
matched on any combination of type, category, priority and submitter; NULL
criteria are wildcards. Matching rules are ordered by precedence (lowest first),
then specificity (most criteria first), then creation order. A rule with no
criteria is the catch-all fallback. If no rule matches, the legacy ``Triage``
group is used as a last resort so existing deployments keep working.
"""
from sqlalchemy import or_

from app import db
from app.audit import log_audit
from app.models import Case, Group, RoutingRule, User


def match_rule(case_type=None, category=None, priority=None, submitter_id=None):
    """Return the highest-priority enabled RoutingRule for these attributes."""
    query = RoutingRule.query.filter(RoutingRule.enabled.is_(True))
    for column, value in (
        (RoutingRule.case_type, case_type),
        (RoutingRule.category, category),
        (RoutingRule.priority, priority),
        (RoutingRule.submitter_id, submitter_id),
    ):
        if value:
            query = query.filter(or_(column.is_(None), column == value))
        else:
            query = query.filter(column.is_(None))
    rules = query.all()
    if not rules:
        return None
    return sorted(rules, key=lambda r: (r.precedence, -r.specificity(), r.id))[0]


def apply_routing(case, *, overwrite=False, actor=None, audit=True):
    """Route ``case`` using rules (or the Triage fallback).

    Existing assignments are preserved unless ``overwrite=True`` (used for new
    submissions, where no assignment exists yet). Returns the matched rule, or
    None when only the fallback group was applied.
    """
    rule = match_rule(case.case_type, case.category, case.priority,
                      case.user_id)
    group = rule.group if rule else None
    assignee = rule.assignee if rule else None
    if rule is not None and rule.strategy in ('least_load', 'round_robin'):
        candidates = [u for u in (group.users if group else
                                  User.query.filter(User.is_staff == True,
                                                    User.is_active.is_(True)).all())
                      if u.is_staff and u.is_active] if group else \
            User.query.filter(User.is_staff == True,
                              User.is_active.is_(True)).order_by(User.id).all()
        if candidates:
            if rule.strategy == 'round_robin':
                ordered = sorted(candidates, key=lambda u: u.id)
                picked = next((u for u in ordered
                               if u.id > (rule.last_assigned_id or 0)), ordered[0])
                rule.last_assigned_id = picked.id
            else:
                def open_count(user):
                    return Case.query.filter(
                        Case.assigned_to_id == user.id,
                        Case.status != 'resolved',
                        Case.deleted_at.is_(None)).count()
                picked = min(candidates, key=lambda u: (open_count(u), u.username))
            assignee = picked
        else:
            assignee = None
    if group is None and overwrite:
        # Preserve the old default when no rule covers the submission.
        group = Group.query.filter_by(name='Triage').first()
    if group is not None and (overwrite or case.assignment_group_id is None):
        case.assignment_group_id = group.id
    if (assignee is not None and assignee.is_active and assignee.is_staff
            and (overwrite or case.assigned_to_id is None)):
        target_group = case.assignment_group_id
        assignee_ok = (assignee.is_admin or target_group is None
                       or any(g.id == target_group for g in assignee.groups))
        if assignee_ok:
            case.assigned_to_id = assignee.id
        else:
            assignee = None
    else:
        assignee = None
    case.routing_rule_id = rule.id if rule else None
    if audit:
        log_audit(
            'case_routed', target_type='Case', target_id=case.id,
            user=actor or None,
            details=(f'rule="{rule.name}" rule_id={rule.id}'
                     if rule else 'rule=fallback') +
                    (f' group="{group.name}"' if group else ' group=none') +
                    (f' assignee="{assignee.username}"' if assignee else ''),
        )
    return rule
