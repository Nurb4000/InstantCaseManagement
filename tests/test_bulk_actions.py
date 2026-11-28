"""M4: bulk triage actions (priority, transfer, unassign, reopen, export)."""
import csv
import io
from datetime import datetime

from app import db
from app.models import AuditLog, Case, Comment, Group, User


def _make_case(app, title, *, group_id=None, assigned_to_id=None, status='open'):
    from app.models import User
    with app.app_context():
        submitter = User.query.filter_by(username='staffadmin').one()
        case = Case(title=title, description='d', user_id=submitter.id,
                    case_type='Technical', status=status,
                    assignment_group_id=group_id,
                    assigned_to_id=assigned_to_id, priority='P3')
        db.session.add(case)
        db.session.commit()
        return case.id


def _staff_id(app):
    with app.app_context():
        return User.query.filter_by(username='staffadmin').one().id


def _group(app, name):
    with app.app_context():
        group = Group.query.filter_by(name=name).first()
        if group is None:
            group = Group(name=name)
            db.session.add(group)
            db.session.commit()
        return group.id


def _staff_in_group(app, client, username, group_id):
    client.post('/register', data={
        'username': username, 'email': f'{username}@example.com',
        'password': 'Str0ng!Passw0rd',
    }, follow_redirects=True)
    with app.app_context():
        user = User.query.filter_by(username=username).one()
        user.is_staff = True
        user.email_verified_at = datetime.utcnow()
        user.groups.append(Group.query.get(group_id))
        db.session.commit()
    client.post('/login', data={'username': username,
                                'password': 'Str0ng!Passw0rd'},
                follow_redirects=True)


def test_bulk_change_priority(staff_client, app):
    cid1 = _make_case(app, 'Priority one')
    cid2 = _make_case(app, 'Priority two')

    r = staff_client.post('/bulk-action', data={
        'action': 'change_priority', 'case_ids': [cid1, cid2],
        'priority': 'P1', 'reason': 'escalated by customer',
    }, follow_redirects=True)
    assert r.status_code == 200

    with app.app_context():
        assert [Case.query.get(cid).priority for cid in (cid1, cid2)] == ['P1', 'P1']
        assert Comment.query.filter_by(case_id=cid1,
                                       content='Bulk priority change to P1 (escalated by customer)').first()
        assert AuditLog.query.filter_by(action='case_bulk_priority',
                                        target_id=cid1).first()

    r = staff_client.post('/bulk-action', data={
        'action': 'change_priority', 'case_ids': [cid1], 'priority': 'P9',
        'reason': 'invalid',
    })
    assert r.status_code == 302
    with app.app_context():
        assert Case.query.get(cid1).priority == 'P1'


def test_bulk_transfer_and_unassign_restart_group_timer(staff_client, app):
    triage = _group(app, 'Triage')
    support = _group(app, 'Support')
    cid = _make_case(app, 'Transfer me', group_id=triage, assigned_to_id=_staff_id(app))

    r = staff_client.post('/bulk-action', data={
        'action': 'transfer', 'case_ids': [cid], 'group_id': support,
        'reason': 'routing error',
    })
    assert r.status_code == 302
    with app.app_context():
        case = Case.query.get(cid)
        assert case.assignment_group_id == support
        assert case.assigned_to_id is None
        assert case.ola_started_at is not None
        assert case.ola_group_id == support
        assert AuditLog.query.filter_by(action='case_bulk_transfer',
                                        target_id=cid).first()

    with app.app_context():
        case = Case.query.get(cid)
        case.assigned_to_id = _staff_id(app)
        db.session.commit()

    r = staff_client.post('/bulk-action', data={
        'action': 'unassign', 'case_ids': [cid], 'reason': 'returning to queue',
    })
    assert r.status_code == 302
    with app.app_context():
        case = Case.query.get(cid)
        assert case.assigned_to_id is None
        assert case.ola_started_at is not None
        assert AuditLog.query.filter_by(action='case_bulk_unassign',
                                        target_id=cid).first()


def test_bulk_reopen_only_affects_resolved_cases(staff_client, app):
    from datetime import datetime
    group_id = _group(app, 'Triage')
    with app.app_context():
        submitter = User.query.filter_by(username='staffadmin').one()
        resolved = Case(title='Resolved one', description='d', user_id=submitter.id,
                        status='resolved', resolved_date=datetime.utcnow(),
                        assignment_group_id=group_id)
        open_case = Case(title='Still open', description='d', user_id=submitter.id,
                         status='open', assignment_group_id=group_id)
        db.session.add_all([resolved, open_case])
        db.session.commit()
        resolved_id, open_id = resolved.id, open_case.id

    r = staff_client.post('/bulk-action', data={
        'action': 'reopen', 'case_ids': [resolved_id, open_id],
        'reason': 'customer reported again',
    }, follow_redirects=True)
    assert r.status_code == 200

    with app.app_context():
        assert Case.query.get(resolved_id).status == 'open'
        assert Case.query.get(resolved_id).reopen_reason == 'customer reported again'
        assert Case.query.get(open_id).status == 'open'
        assert Case.query.get(open_id).reopened_at is None


def test_bulk_export_selected_is_scoped_and_has_triage_columns(staff_client, app):
    triage = _group(app, 'Triage')
    other = _group(app, 'OtherGroup')
    selected = _make_case(app, 'Selected', group_id=triage, assigned_to_id=_staff_id(app))
    _make_case(app, 'Not selected', group_id=triage)
    foreign = _make_case(app, 'Foreign', group_id=other)

    r = staff_client.post('/bulk-action', data={
        'action': 'export_selected', 'case_ids': [selected, foreign],
    })
    assert r.status_code == 200
    assert r.mimetype == 'text/csv'
    rows = list(csv.reader(io.StringIO(r.get_data(as_text=True))))
    assert len(rows) == 3  # header + selected + foreign (admin sees both)
    assert {row[0] for row in rows[1:]} == {str(selected), str(foreign)}

    # A non-admin staff member cannot export cases outside their groups.
    client = app.test_client()
    _staff_in_group(app, client, 'scopedstaff', triage)
    r = client.post('/bulk-action', data={
        'action': 'export_selected', 'case_ids': [selected, foreign],
    })
    rows = list(csv.reader(io.StringIO(r.get_data(as_text=True))))
    assert {row[0] for row in rows[1:]} == {str(selected)}


def test_bulk_controls_render_for_admin(staff_client):
    html = staff_client.get('/cases').get_data(as_text=True)
    for action in ('change_priority', 'transfer', 'unassign', 'reopen',
                   'export_selected'):
        assert f'value="{action}"' in html
    assert 'name="priority"' in html
    assert 'name="group_id"' in html
