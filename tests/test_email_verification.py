"""M19 — email verification for self-registered accounts."""
import re

from app import db
from app.models import AuthToken, EmailLog, User

_PASSWORD = 'Str0ng!Passw0rd'


def _register(app, monkeypatch, username='newuser', email='newuser@example.com'):
    sent = []
    monkeypatch.setattr(
        'app.routes.auth.send_email_result',
        lambda *args, **kwargs: (sent.append((args, kwargs)) or (True, 'sent')))
    response = app.test_client().post('/register', data={
        'username': username, 'email': email, 'password': _PASSWORD,
    }, follow_redirects=True)
    assert response.status_code == 200
    return sent


def _token(sent):
    assert len(sent) == 1
    match = re.search(r'/verify-email/([A-Za-z0-9_\\-]+)', sent[0][0][2])
    assert match, sent[0][0][2]
    return match.group(1)


def test_self_registration_blocks_case_submission_until_verified(app, monkeypatch):
    sent = _register(app, monkeypatch)
    raw = _token(sent)
    with app.app_context():
        user = User.query.filter_by(username='newuser').one()
        assert user.email_verified_at is None
        token = AuthToken.query.one()
        assert token.purpose == 'email_verification'
        assert token.token_hash != raw
        assert token.expires_at > token.created_at

    client = app.test_client()
    client.post('/login', data={'username': 'newuser', 'password': _PASSWORD})
    dashboard = client.get('/dashboard').get_data(as_text=True)
    assert 'Your email address is not verified' in dashboard

    blocked = client.post('/submit_case', data={'title': 'x'},
                          follow_redirects=True)
    assert 'verify your email address before submitting' in (
        blocked.get_data(as_text=True).lower())

    verified = client.get(f'/verify-email/{raw}', follow_redirects=True)
    assert 'Email address verified' in verified.get_data(as_text=True)
    with app.app_context():
        assert User.query.filter_by(username='newuser').one().email_verified_at
        assert AuthToken.query.one().used_at is not None

    # The link is single-use.
    reuse = app.test_client().get(f'/verify-email/{raw}', follow_redirects=True)
    assert 'invalid or has expired' in reuse.get_data(as_text=True)
    # Case submission now reaches the form (invalid data -> form errors, not a
    # verification redirect).
    allowed = client.post('/submit_case', data={'title': 'x'},
                          follow_redirects=True)
    assert 'verify your email address before submitting' not in (
        allowed.get_data(as_text=True).lower())


def test_resend_is_limited_and_links_do_not_leak_into_outbox(app, monkeypatch):
    _register(app, monkeypatch)
    sent_calls = []
    monkeypatch.setattr(
        'app.routes.auth.send_email_result',
        lambda *args, **kwargs: (sent_calls.append((args, kwargs)) or (True, 'sent')))
    client = app.test_client()
    client.post('/login', data={'username': 'newuser', 'password': _PASSWORD})

    # The registration token already counts toward the three-per-hour cap.
    for _ in range(2):
        response = client.post('/resend-verification', follow_redirects=True)
        assert response.status_code == 200
    assert len(sent_calls) == 2
    limited = client.post('/resend-verification', follow_redirects=True)
    assert 'Too many verification emails' in limited.get_data(as_text=True)
    assert len(sent_calls) == 2

    # The fallback outbox must redact verification links too.
    with app.app_context():
        from app.email import send_email
        send_email('newuser@example.com', 'Verify', 'http://localhost/verify-email/secret',
                   log_body=False)
        log = EmailLog.query.order_by(EmailLog.id.desc()).first()
        assert 'verify-email/' not in log.body


def test_verification_token_cannot_reset_a_password(app, monkeypatch):
    sent = _register(app, monkeypatch)
    raw = _token(sent)
    from app.auth_tokens import consume_token
    with app.app_context():
        assert consume_token(raw, 'password_reset') is None
        assert consume_token(raw, 'email_verification') is not None
        assert User.query.filter_by(username='newuser').one().check_password(
            _PASSWORD)


def test_email_uniqueness_is_case_insensitive(app, monkeypatch):
    _register(app, monkeypatch, email='Mixed.Case@Example.com')
    duplicate = app.test_client().post('/register', data={
        'username': 'other', 'email': 'mixed.case@example.com',
        'password': _PASSWORD,
    }, follow_redirects=True)
    assert 'Username or email already exists' in duplicate.get_data(as_text=True)
    with app.app_context():
        assert User.query.count() == 1


def test_admin_can_toggle_user_email_verification(staff_client, app, monkeypatch):
    _register(app, monkeypatch, username='toggle', email='toggle@example.com')
    with app.app_context():
        user = User.query.filter_by(username='toggle').one()
        user_id = user.id
        assert user.email_verified_at is None

    edit_page = staff_client.get(f'/admin/users/{user_id}/edit').get_data(as_text=True)
    assert 'Email address is verified' in edit_page

    # Admin checks the box: the address is marked verified.
    response = staff_client.post(f'/admin/users/{user_id}/edit', data={
        'username': 'toggle', 'email': 'toggle@example.com',
        'email_verified': 'y',
    }, follow_redirects=True)
    assert 'User updated' in response.get_data(as_text=True)
    with app.app_context():
        assert User.query.get(user_id).email_verified_at is not None
    detail = staff_client.get(f'/admin/users/{user_id}').get_data(as_text=True)
    assert 'Verified' in detail

    # Admin unchecks the box: the user must verify again before submitting.
    staff_client.post(f'/admin/users/{user_id}/edit', data={
        'username': 'toggle', 'email': 'toggle@example.com',
    }, follow_redirects=True)
    with app.app_context():
        assert User.query.get(user_id).email_verified_at is None
    user_client = app.test_client()
    user_client.post('/login', data={'username': 'toggle', 'password': _PASSWORD})
    blocked = user_client.post('/submit_case', data={'title': 'x'},
                               follow_redirects=True)
    assert 'verify your email address before submitting' in (
        blocked.get_data(as_text=True).lower())

    # Admin checks the box again: case submission is allowed again.
    staff_client.post(f'/admin/users/{user_id}/edit', data={
        'username': 'toggle', 'email': 'toggle@example.com',
        'email_verified': 'y',
    }, follow_redirects=True)
    allowed = user_client.post('/submit_case', data={'title': 'x'},
                               follow_redirects=True)
    assert 'verify your email address before submitting' not in (
        allowed.get_data(as_text=True).lower())


def test_admin_created_accounts_are_verified(staff_client, app):
    created = staff_client.post('/admin/users/create', data={
        'username': 'trusted', 'email': 'trusted@example.com',
        'password': _PASSWORD, 'confirm_password': _PASSWORD,
    }, follow_redirects=True)
    assert created.status_code == 200
    with app.app_context():
        user = User.query.filter_by(username='trusted').one()
        assert user.email_verified_at is not None
