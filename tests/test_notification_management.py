"""M3: notification event coverage, management actions and preferences."""
from app import db
from app.models import Case, Notification, User
from app.notifications import create_notification, wants_email


def _seed(app, recipient_id, event_type='assigned', *, read=False,
          archived=False, case_id=None):
    with app.app_context():
        from datetime import datetime
        n = Notification(recipient_id=recipient_id, case_id=case_id,
                         event_type=event_type, title=f'{event_type} event',
                         body='body', is_read=read,
                         read_at=datetime.utcnow() if read else None,
                         archived_at=datetime.utcnow() if archived else None)
        db.session.add(n)
        db.session.commit()
        return n.id


def _uid(app, username='staffadmin'):
    with app.app_context():
        return User.query.filter_by(username=username).one().id


def test_read_and_read_all_set_read_at(staff_client, app):
    uid = _uid(app)
    nid = _seed(app, uid)
    r = staff_client.post(f'/notifications/{nid}/read', follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        n = Notification.query.get(nid)
        assert n.is_read is True and n.read_at is not None

    nid2 = _seed(app, uid, event_type='comment')
    r = staff_client.post('/notifications/read-all', follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Notification.query.get(nid2).read_at is not None
        assert Notification.unread_count(uid) == 0


def test_archive_restore_and_filters(staff_client, app):
    uid = _uid(app)
    inbox_id = _seed(app, uid, event_type='assigned')
    archived_id = _seed(app, uid, event_type='comment', archived=True)
    with app.app_context():
        assert Notification.unread_count(uid) == 1  # archived excluded

    html = staff_client.get('/notifications?scope=archived').get_data(as_text=True)
    center = html.split('<ul class="list-group list-group-flush">')[1].split('</ul>')[0]
    assert 'comment event' in center and 'assigned event' not in center

    r = staff_client.post(f'/notifications/{archived_id}/restore',
                          follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Notification.query.get(archived_id).archived_at is None

    r = staff_client.post(f'/notifications/{inbox_id}/archive',
                          follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Notification.query.get(inbox_id).archived_at is not None

    html = staff_client.get('/notifications?event_type=assigned').get_data(as_text=True)
    assert 'No notifications in this view.' in html  # assigned one is archived


def test_archive_read_bulk(staff_client, app):
    uid = _uid(app)
    _seed(app, uid, read=True)
    staff_client.post('/notifications/archive-read', follow_redirects=True)
    with app.app_context():
        assert Notification.query.filter_by(recipient_id=uid).filter(
            Notification.archived_at.isnot(None)).count() == 1


def test_notification_links_to_case(staff_client, app):
    uid = _uid(app)
    with app.app_context():
        case = Case(title='Linked case', description='d', user_id=uid,
                    case_type='Technical', status='open')
        db.session.add(case)
        db.session.commit()
        cid = case.id
    _seed(app, uid, case_id=cid)
    html = staff_client.get('/notifications').get_data(as_text=True)
    assert f'/case/{cid}' in html


def test_preferences_control_in_app_and_email(staff_client, app):
    uid = _uid(app)
    with app.app_context():
        user = User.query.get(uid)
        assert user.notify_in_app and user.notify_email

    r = staff_client.post('/settings/notifications', data={
        'notify_in_app': '1', 'notify_events': ['comment'],
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        user = User.query.get(uid)
        assert user.notify_in_app is True
        assert user.notify_email is False  # unchecked email channel
        assert user.notify_events == 'comment'

    with app.app_context():
        assert not create_notification(None, user, 'assigned', 'nope')
        assert create_notification(None, user, 'comment', 'yes')
        assert wants_email(user, 'assigned') is False
        assert wants_email(user, 'comment') is False  # email channel off

    r = staff_client.post('/settings/notifications', data={
        'notify_in_app': '1', 'notify_email': '1',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        user = User.query.get(uid)
        assert user.notify_events is None  # empty selection means all
        assert wants_email(user, 'assigned') is True


def test_workflow_events_are_recorded(staff_client, app):
    """Resolution and state changes now create in-app notifications too."""
    uid = _uid(app)
    with app.app_context():
        case = Case(title='Event case', description='d', user_id=uid,
                    assigned_to_id=uid, case_type='Technical', status='open',
                    priority='P2')
        db.session.add(case)
        db.session.commit()
        cid = case.id

    r = staff_client.post(f'/case/{cid}/resolve', data={
        'resolve_reason': 'fixed',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        types = {n.event_type for n in Notification.query.filter_by(case_id=cid)}
        assert 'resolved' in types
