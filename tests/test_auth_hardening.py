"""M20 — MFA challenge expiry/attempt limits, TOTP replay protection, proxy trust."""
import base64
from datetime import datetime, timedelta

from app import db
from app.models import User

SECRET = base64.b32encode(b'abcdefghijklmnop').decode()
PASSWORD = 'Str0ng!Passw0rd!'


def _user(app, username='mfaharden'):
    with app.app_context():
        user = User(username=username, email=f'{username}@example.com',
                    totp_secret=SECRET)
        user.set_password(PASSWORD)
        db.session.add(user)
        db.session.commit()
        return user.id


def _at_mfa(client):
    response = client.post('/login', data={'username': 'mfaharden',
                                           'password': PASSWORD},
                           follow_redirects=False)
    assert response.status_code == 302
    assert response.headers['Location'].endswith('/login/two-factor')


def test_mfa_pending_login_expires(app):
    _user(app)
    client = app.test_client()
    _at_mfa(client)
    with client.session_transaction() as session:
        session['mfa_started_at'] = (
            datetime.utcnow() - timedelta(minutes=6)).isoformat()
    response = client.post('/login/two-factor', data={'code': '123456'},
                           follow_redirects=True)
    assert 'expired' in response.get_data(as_text=True).lower()
    assert client.get('/dashboard').status_code == 302
    with client.session_transaction() as session:
        assert 'mfa_user_id' not in session


def test_mfa_attempt_limit_locks_the_pending_login(app):
    _user(app)
    client = app.test_client()
    _at_mfa(client)
    for _ in range(4):
        response = client.post('/login/two-factor', data={'code': '000000'})
        assert response.status_code == 200
    final = client.post('/login/two-factor', data={'code': '000000'},
                        follow_redirects=True)
    assert 'Too many failed verification attempts' in final.get_data(as_text=True)
    assert client.get('/dashboard').status_code == 302
    with client.session_transaction() as session:
        assert 'mfa_user_id' not in session


def test_totp_step_cannot_be_replayed(app, monkeypatch):
    uid = _user(app)
    fixed = 1_800_000_000
    monkeypatch.setattr('app.totp.time.time', lambda: fixed)
    from app import totp
    code = totp.totp_code(SECRET, now=fixed)

    first = app.test_client()
    _at_mfa(first)
    assert first.post('/login/two-factor', data={'code': code},
                      follow_redirects=False).status_code == 302
    assert first.get('/dashboard').status_code == 200
    with app.app_context():
        assert User.query.get(uid).totp_last_step == fixed // 30

    first.get('/logout')
    second = app.test_client()
    _at_mfa(second)
    response = second.post('/login/two-factor', data={'code': code},
                           follow_redirects=True)
    assert 'Invalid verification code' in response.get_data(as_text=True)
    assert second.get('/dashboard').status_code == 302


def test_mfa_route_is_rate_limited(app, monkeypatch):
    import app.routes.auth as auth_routes
    _user(app)
    monkeypatch.setattr(auth_routes, 'MFA_MAX_ATTEMPTS', 100)
    client = app.test_client()
    _at_mfa(client)
    statuses = [client.post('/login/two-factor',
                            data={'code': '000000'}).status_code
                for _ in range(11)]
    assert 429 in statuses


def test_proxy_fix_is_opt_in(app, monkeypatch, tmp_path):
    from app import create_app
    db_path = tmp_path / 'proxy.db'

    def whoami():
        from flask import request
        return request.remote_addr

    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{db_path}')
    monkeypatch.delenv('PROXY_FIX', raising=False)
    plain = create_app(testing=True)
    plain.add_url_rule('/_whoami', 'plain_whoami', whoami)
    spoofed = plain.test_client().get(
        '/_whoami', headers={'X-Forwarded-For': '203.0.113.7'}).get_data(as_text=True)
    assert spoofed != '203.0.113.7'

    monkeypatch.setenv('PROXY_FIX', 'true')
    monkeypatch.setenv('TRUSTED_PROXY_HOPS', '1')
    proxied = create_app(testing=True)
    proxied.add_url_rule('/_whoami', 'proxy_whoami', whoami)
    trusted = proxied.test_client().get(
        '/_whoami', headers={'X-Forwarded-For': '203.0.113.7'}).get_data(as_text=True)
    assert trusted == '203.0.113.7'
