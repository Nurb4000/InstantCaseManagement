"""Regression tests for Phase 1 UI wiring fixes (H1, H2, H3, L3, L7)."""
import re

from app import db
from app.models import Case, Group, Notification, User


def _csrf_token(html):
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, 'no CSRF token rendered in form'
    return match.group(1)


def test_admin_user_detail_shows_user_and_group_controls(staff_client, app):
    with app.app_context():
        other = User(username='detailuser', email='detail@example.com')
        other.set_password('Str0ng!Passw0rd')
        db.session.add(other)
        db.session.commit()
        user_id = other.id
        staff = User.query.filter_by(username='staffadmin').first()
        triage = Group.query.filter_by(name='Triage').first()
        db.session.add(Case(title='Unassigned', description='Needs triage',
                            user_id=staff.id, assignment_group_id=triage.id))
        db.session.commit()

    response = staff_client.get(f'/admin/users/{user_id}')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'detailuser' in html
    assert 'Group Memberships' in html
    assert 'Reset Password' in html
    assert 'Manage States' not in html
    # H3: the settings page must be reachable from the admin navigation.
    assert '/admin/settings' in html
    # L7: unassigned badge links to the actual dashboard section.
    assert '/dashboard#unassigned' in html


def test_notification_forms_work_with_csrf_enabled(plain_client, app):
    with app.app_context():
        user = User.query.filter_by(username='plainuser').first()
        user_id = user.id
        notif = Notification(recipient_id=user_id, event_type='assigned',
                             title='Test notification', body='Details')
        db.session.add(notif)
        db.session.commit()
        notif_id = notif.id

    app.config['WTF_CSRF_ENABLED'] = True
    html = plain_client.get('/notifications').get_data(as_text=True)
    token = _csrf_token(html)
    response = plain_client.post(f'/notifications/{notif_id}/read',
                                 data={'csrf_token': token})
    assert response.status_code == 302
    with app.app_context():
        assert Notification.query.get(notif_id).is_read is True

    html = plain_client.get('/notifications').get_data(as_text=True)
    token = _csrf_token(html)
    response = plain_client.post('/notifications/read-all',
                                 data={'csrf_token': token})
    assert response.status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(recipient_id=user_id, is_read=False).count() == 0


def test_forced_reset_still_allows_logout_and_two_factor_settings(plain_client, app):
    with app.app_context():
        user = User.query.filter_by(username='plainuser').first()
        user.force_password_reset = True
        db.session.commit()

    mfa = plain_client.get('/settings/two-factor')
    assert mfa.status_code == 200
    logout = plain_client.get('/logout')
    assert logout.status_code == 302
    assert '/login' in logout.headers['Location']
