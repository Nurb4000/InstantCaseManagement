"""M11: internal notes stay staff-only in UI, email, KB and reports."""
from datetime import datetime, timedelta

from app import db
from app.models import Case, Comment, Group, Notification, User


def _case(app, user_id, group_id):
    with app.app_context():
        case = Case(title='Internal note case', description='d',
                    user_id=user_id, case_type='Technical', status='open',
                    assignment_group_id=group_id)
        db.session.add(case)
        db.session.commit()
        return case.id


def _group_id(app):
    with app.app_context():
        group = Group.query.filter_by(name='Triage').first()
        if group is None:
            group = Group(name='Triage')
            db.session.add(group)
            db.session.commit()
        return group.id


def _customer_client(app):
    """Separate client: registering on an already-authenticated client fails."""
    client = app.test_client()
    client.post('/register', data={
        'username': 'plainuser', 'email': 'plainuser@example.com',
        'password': 'Str0ng!Passw0rd',
    }, follow_redirects=True)
    client.post('/login', data={'username': 'plainuser',
                                'password': 'Str0ng!Passw0rd'},
                follow_redirects=True)
    return client


def _user_id(app, username):
    with app.app_context():
        return User.query.filter_by(username=username).one().id


def test_internal_note_is_hidden_from_submitter(staff_client, app):
    customer = _customer_client(app)
    case_id = _case(app, _user_id(app, 'plainuser'), _group_id(app))

    r = staff_client.post(f'/case/{case_id}/comment', data={
        'content': 'INTERNAL_CUSTOMER_SECRET', 'is_internal': '1',
    }, follow_redirects=True)
    assert r.status_code == 200

    staff_html = staff_client.get(f'/case/{case_id}').get_data(as_text=True)
    assert 'INTERNAL_CUSTOMER_SECRET' in staff_html
    assert 'Internal note' in staff_html

    customer_html = customer.get(f'/case/{case_id}').get_data(as_text=True)
    assert 'INTERNAL_CUSTOMER_SECRET' not in customer_html
    assert 'Internal note (visible to staff only' not in customer_html

    with app.app_context():
        comment = Comment.query.filter_by(case_id=case_id).one()
        assert comment.is_internal is True
        # The customer is never a notification recipient for an internal note.
        assert not Notification.query.filter_by(
            case_id=case_id, recipient_id=_user_id(app, 'plainuser')).first()


def test_submitter_cannot_mark_a_public_comment_internal(plain_client, app):
    case_id = _case(app, _user_id(app, 'plainuser'), _group_id(app))
    r = plain_client.post(f'/case/{case_id}/comment', data={
        'content': 'public question', 'is_internal': '1',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Comment.query.filter_by(case_id=case_id).one().is_internal is False


def test_internal_notes_are_excluded_from_kb_and_first_response(staff_client, app):
    from app.knowledge import draft_from_case
    from app.routes.reports import _first_response_times

    uid = _user_id(app, 'staffadmin')
    case_id = _case(app, uid, _group_id(app))
    # M6: first-response metrics use business hours, so anchor the fixture
    # inside a weekday business window instead of "now" (which may be a weekend).
    now = datetime(2026, 3, 2, 14, 0, 0)  # Monday
    with app.app_context():
        case = Case.query.get(case_id)
        case.created_date = now - timedelta(hours=5)
        db.session.add_all([
            Comment(content='INTERNAL_ONLY_MARKER', user_id=uid, case_id=case_id,
                    is_internal=True,
                    created_date=now - timedelta(hours=4)),
            Comment(content='public resolution', user_id=uid, case_id=case_id,
                    is_internal=False,
                    created_date=now - timedelta(hours=3)),
        ])
        db.session.commit()

        draft = draft_from_case(case)
        assert 'INTERNAL_ONLY_MARKER' not in draft['body']
        assert 'public resolution' in draft['body']

        times = _first_response_times([case])
        assert len(times) == 1
        # Public comment at 11:00, created at 09:00: 2 business hours.
        # The internal note at 10:00 must not count as the first response.
        assert abs(times[0] - 2.0) < 0.01
