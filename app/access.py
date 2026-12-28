"""Shared case-access policy.

Group membership is the action boundary for non-admin staff. Admins can act on
all cases. A submitter can view their own case, but only staff can manage it.
"""
from app import db
from app.models import Case


def user_group_ids(user):
    return [g.id for g in getattr(user, 'groups', []) or []]


def can_view_case(user, case):
    if not getattr(user, 'is_authenticated', False) or case is None:
        return False
    if user.is_admin or case.user_id == user.id:
        return True
    if user.is_staff:
        return (case.assigned_to_id == user.id
                or case.assignment_group_id in set(user_group_ids(user)))
    return False


def can_manage_case(user, case):
    if not getattr(user, 'is_authenticated', False) or not user.is_staff:
        return False
    if user.is_admin:
        return True
    return (case.assigned_to_id == user.id
            or case.assignment_group_id in set(user_group_ids(user)))


def scope_cases_for_staff(query, user):
    """Limit a case query to cases the staff user may read.

    Admins see every row. Non-admin staff see cases in their groups. A staff
    user with no groups sees no staff-scoped rows (their own submissions are
    still visible through the owner check in ``can_view_case``).
    """
    if not getattr(user, 'is_authenticated', False) or user.is_admin:
        return query
    group_ids = user_group_ids(user)
    clauses = [Case.assigned_to_id == user.id]
    if group_ids:
        clauses.append(Case.assignment_group_id.in_(group_ids))
    return query.filter(db.or_(*clauses))
