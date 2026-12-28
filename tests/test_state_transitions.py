"""M10: guarded state transitions and structured state history."""
from datetime import datetime

from app import db
from app.models import (AuditLog, Case, CaseCategory, CaseState, CaseStateHistory,
                        CaseStateTransition, Comment, Notification, User)

PASSWORD = 'Str0ng!Passw0rd'


def _seed(app):
    with app.app_context():
        for order, name in enumerate(('New', 'Open', 'Waiting on Customer',
                                      'Resolved')):
            if not CaseState.query.filter_by(name=name).first():
                db.session.add(CaseState(name=name, sort_order=order))
        if not CaseCategory.query.filter_by(name='Software').first():
            db.session.add(CaseCategory(name='Software', sort_order=0))
        db.session.commit()


def _state_id(app, name):
    with app.app_context():
        return CaseState.query.filter_by(name=name).first().id


def _case(app, title='Sample case', *, owner=None, assignee=None, state='New'):
    with app.app_context():
        user = (User.query.filter_by(username='staffadmin').first() or
                User.query.first())
        case = Case(
            title=title,
            description='Sample description for state testing.',
            case_type='Technical', category='Software', status='open',
            state_id=_state_id(app, state),
            user_id=owner or user.id,
            assigned_to_id=assignee,
        )
        db.session.add(case)
        db.session.commit()
        return case.id


def _staff_client(client, app, username):
    """Register + log in a staff user who is NOT an admin."""
    client.post('/register', data={
        'username': username, 'email': f'{username}@example.com',
        'password': PASSWORD,
    }, follow_redirects=True)
    with app.app_context():
        user = User.query.filter_by(username=username).first()
        user.is_staff = True
        user.email_verified_at = datetime.utcnow()
        db.session.commit()
    client.post('/login', data={'username': username, 'password': PASSWORD},
                follow_redirects=True)
    return client


def _edit(client, case_id, state_name, reason=''):
    return client.post(f'/case/{case_id}/edit', data={
        'title': 'Sample case',
        'description': 'Sample description for state testing.',
        'case_type': 'Technical', 'category': 'Software',
        'submitted_for': '', 'priority': '',
        'state_id': str(_state_id(client.application, state_name)),
        'state_change_reason': reason,
    }, follow_redirects=True)


def _rule(app, from_state, to_state, *, roles='any', requires_reason=True,
          enabled=True, note=None):
    with app.app_context():
        rule = CaseStateTransition(
            from_state_id=_state_id(app, from_state) if from_state else None,
            to_state_id=_state_id(app, to_state) if to_state else None,
            allowed_roles=roles, requires_reason=requires_reason,
            enabled=enabled, note=note)
        db.session.add(rule)
        db.session.commit()
        return rule.id


def test_legacy_behavior_still_requires_a_reason(staff_client, app):
    _seed(app)
    cid = _case(app)

    r = _edit(staff_client, cid, 'Open', reason='  ')
    assert r.status_code == 200
    assert b'reason is required' in r.data.lower()
    with app.app_context():
        assert Case.query.get(cid).state.name == 'New'
        assert CaseStateHistory.query.filter_by(case_id=cid).count() == 0

    r = _edit(staff_client, cid, 'Open', reason='Initial triage')
    assert r.status_code == 200
    with app.app_context():
        assert Case.query.get(cid).state.name == 'Open'
        history = CaseStateHistory.query.filter_by(case_id=cid).one()
        assert history.from_state_name == 'New'
        assert history.to_state_name == 'Open'
        assert history.reason == 'Initial triage'
        assert history.actor_name == 'staffadmin'
        assert history.actor_id is not None
        assert Comment.query.filter_by(
            case_id=cid, content='State changed: Initial triage').count() == 1
        assert AuditLog.query.filter_by(
            action='case_state_change', target_id=cid).count() == 1
        assert Notification.query.filter_by(
            case_id=cid, event_type='state_changed').count() >= 1


def test_disabled_rule_forbids_transition(staff_client, app):
    _seed(app)
    cid = _case(app)
    _rule(app, 'New', 'Resolved', enabled=False, note='Requires approval workflow')
    r = _edit(staff_client, cid, 'Resolved', reason='Seems done')
    assert r.status_code == 200
    assert b'not allowed' in r.data.lower()
    with app.app_context():
        assert Case.query.get(cid).state.name == 'New'
        assert CaseStateHistory.query.filter_by(case_id=cid).count() == 0


def test_rule_can_require_a_reason(staff_client, app):
    _seed(app)
    cid = _case(app)
    _rule(app, 'New', 'Open', requires_reason=True)
    assert b'reason is required' in _edit(
        staff_client, cid, 'Open', reason='').data.lower()
    assert b'state history' in _edit(
        staff_client, cid, 'Open', reason='Reviewed').data.lower()
    with app.app_context():
        history = CaseStateHistory.query.filter_by(case_id=cid).one()
        assert history.reason == 'Reviewed'


def test_role_rule_blocks_non_admin_staff(client, app):
    _seed(app)
    staff = _staff_client(client, app, 'rule_staff')
    with app.app_context():
        owner = User.query.filter_by(username='rule_staff').first().id
    cid = _case(app, owner=owner, assignee=owner)
    _rule(app, 'New', 'Open', roles='admin')

    r = _edit(staff, cid, 'Open', reason='Please')
    assert r.status_code == 200
    assert b'your role cannot' in r.data.lower()
    with app.app_context():
        assert Case.query.get(cid).state.name == 'New'
        assert CaseStateHistory.query.filter_by(case_id=cid).count() == 0


def test_assigned_role_allows_the_assignee_only(client, app):
    _seed(app)
    staff = _staff_client(client, app, 'assignee_staff')
    with app.app_context():
        actor_id = User.query.filter_by(username='assignee_staff').first().id
        other = User(username='other_staff', email='other_staff@example.com')
        other.set_password(PASSWORD)
        db.session.add(other)
        db.session.commit()
        other_id = other.id
    cid = _case(app, owner=other_id, assignee=actor_id)
    _rule(app, 'New', 'Open', roles='assigned', requires_reason=False)

    r = _edit(staff, cid, 'Open', reason='')
    assert r.status_code == 200
    with app.app_context():
        assert Case.query.get(cid).state.name == 'Open'
        history = CaseStateHistory.query.filter_by(case_id=cid).one()
        assert history.reason is None

    # A different case in a group the actor belongs to, but assigned to someone
    # else, is blocked by the role rule.
    from app.models import Group
    with app.app_context():
        actor = User.query.filter_by(username='assignee_staff').first()
        group = Group(name='Role Group')
        db.session.add(group)
        db.session.commit()
        actor.groups.append(group)
        db.session.commit()
        group_id = group.id
    cid2 = _case(app, title='Not mine', owner=other_id, assignee=other_id)
    with app.app_context():
        Case.query.get(cid2).assignment_group_id = group_id
        db.session.commit()
    r = _edit(staff, cid2, 'Open', reason='')
    assert b'your role cannot' in r.data.lower()
    with app.app_context():
        assert Case.query.get(cid2).state.name == 'New'


def test_specific_rule_beats_wildcard(staff_client, app):
    _seed(app)
    cid = _case(app)
    _rule(app, None, None, enabled=False)
    _rule(app, 'New', 'Open', enabled=True, requires_reason=True)
    r = _edit(staff_client, cid, 'Open', reason='Explicitly allowed')
    assert r.status_code == 200
    with app.app_context():
        assert Case.query.get(cid).state.name == 'Open'
        assert CaseStateHistory.query.filter_by(case_id=cid).count() == 1


def test_bulk_change_respects_guard(staff_client, app):
    _seed(app)
    cid = _case(app)
    _rule(app, 'New', 'Resolved', enabled=False)
    r = staff_client.post('/bulk-action', data={
        'action': 'change_state', 'case_ids': [cid],
        'state_id': str(_state_id(app, 'Resolved')),
        'reason': 'Bulk reason',
    }, follow_redirects=True)
    assert r.status_code == 200
    assert b'not allowed' in r.data.lower()
    with app.app_context():
        assert Case.query.get(cid).state.name == 'New'
        assert CaseStateHistory.query.filter_by(case_id=cid).count() == 0

    # Remove the rule; the same bulk change now succeeds and is recorded.
    with app.app_context():
        CaseStateTransition.query.delete()
        db.session.commit()
    r = staff_client.post('/bulk-action', data={
        'action': 'change_state', 'case_ids': [cid],
        'state_id': str(_state_id(app, 'Resolved')), 'reason': 'Bulk reason',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Case.query.get(cid).state.name == 'Resolved'
        history = CaseStateHistory.query.filter_by(case_id=cid).one()
        assert history.reason == 'Bulk reason'
        assert AuditLog.query.filter_by(
            action='case_bulk_state', target_id=cid).count() == 1


def test_admin_can_manage_rules_and_state_deletion_is_guarded(staff_client, app):
    _seed(app)
    new_id, open_id = _state_id(app, 'New'), _state_id(app, 'Open')

    list_page = staff_client.get('/admin/transitions')
    assert list_page.status_code == 200
    assert b'State Transition Rules' in list_page.data

    r = staff_client.post('/admin/transitions/create', data={
        'from_state_id': str(new_id), 'to_state_id': str(open_id),
        'allowed_roles': 'staff,admin', 'requires_reason': 'y',
        'enabled': 'y', 'note': 'Triage approval',
    }, follow_redirects=True)
    assert r.status_code == 200
    assert b'rule created' in r.data.lower()
    with app.app_context():
        rule = CaseStateTransition.query.one()
        assert rule.allowed_roles == 'staff,admin'
        assert rule.note == 'Triage approval'
        rule_id = rule.id

    # Referenced states cannot be deleted while the rule exists.
    r = staff_client.post(f'/admin/states/{new_id}/delete', follow_redirects=True)
    assert b'referenced by' in r.data.lower()
    with app.app_context():
        assert CaseState.query.get(new_id) is not None

    r = staff_client.post(f'/admin/transitions/{rule_id}/edit', data={
        'from_state_id': str(new_id), 'to_state_id': str(open_id),
        'allowed_roles': 'admin', 'requires_reason': 'y', 'enabled': '',
        'note': 'Disabled for now',
    }, follow_redirects=True)
    assert b'rule updated' in r.data.lower()
    with app.app_context():
        rule = CaseStateTransition.query.get(rule_id)
        assert not rule.enabled
        assert rule.allowed_roles == 'admin'

    r = staff_client.post(f'/admin/transitions/{rule_id}/delete',
                          follow_redirects=True)
    assert b'rule deleted' in r.data.lower()
    with app.app_context():
        assert CaseStateTransition.query.count() == 0


def test_form_rejects_unknown_role(staff_client, app):
    _seed(app)
    r = staff_client.post('/admin/transitions/create', data={
        'from_state_id': '0', 'to_state_id': '0',
        'allowed_roles': 'wizard', 'requires_reason': 'y', 'enabled': 'y',
    }, follow_redirects=True)
    assert r.status_code == 200
    assert b'unknown role' in r.data.lower()
    with app.app_context():
        assert CaseStateTransition.query.count() == 0
