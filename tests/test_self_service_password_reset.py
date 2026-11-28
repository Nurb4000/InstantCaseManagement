"""H9 — self-service password reset with single-use hashed tokens."""
import re
from datetime import datetime, timedelta

from app import db
from app.models import AuthToken, EmailLog, User


def _make_user(app, username='resetme'):
    with app.app_context():
        user = User(username=username, email=f'{username}@example.com')
        user.set_password('Str0ng!Passw0rd')
        db.session.add(user)
        db.session.commit()
        return user.id


def _request_reset(app, monkeypatch, email='resetme@example.com'):
    sent = []

    def fake_send(to, subject, body, case_id=None, log_body=True):
        sent.append((to, subject, body))

    monkeypatch.setattr('app.routes.auth.send_email', fake_send)
    client = app.test_client()
    response = client.post('/forgot-password', data={'email': email},
                           follow_redirects=True)
    assert response.status_code == 200
    return client, sent


def _token_from(sent):
    assert len(sent) == 1
    match = re.search(r'/reset-password/([A-Za-z0-9_\-]+)', sent[0][2])
    assert match, sent[0][2]
    return match.group(1)


def test_forgot_password_sends_hashed_single_use_link(app, monkeypatch):
    _make_user(app)
    _, sent = _request_reset(app, monkeypatch)
    raw = _token_from(sent)
    with app.app_context():
        token = AuthToken.query.one()
        assert token.purpose == 'password_reset'
        assert token.token_hash != raw
        assert token.used_at is None
        assert token.expires_at > datetime.utcnow()
        assert raw in sent[0][2]  # the raw secret only exists in the mail body

    # Security mail is redacted when it falls back to the database outbox.
    with app.app_context():
        from app.email import send_email
        send_email('resetme@example.com', 'Reset', f'link: {raw}',
                   log_body=False)
        log = EmailLog.query.order_by(EmailLog.id.desc()).first()
        assert raw not in log.body

    client = app.test_client()
    assert client.get(f'/reset-password/{raw}').status_code == 200
    done = client.post(f'/reset-password/{raw}', data={
        'new_password': 'Str0ng!BrandNew1!',
        'confirm_password': 'Str0ng!BrandNew1!',
    }, follow_redirects=True)
    assert done.status_code == 200
    assert 'Password reset' in done.get_data(as_text=True)

    with app.app_context():
        user = User.query.one()
        assert user.check_password('Str0ng!BrandNew1!')
        assert not user.check_password('Str0ng!Passw0rd')
        assert AuthToken.query.one().used_at is not None

    # A second client cannot redeem the consumed token.
    reuse = app.test_client()
    again = reuse.get(f'/reset-password/{raw}', follow_redirects=True)
    assert 'invalid or has expired' in again.get_data(as_text=True)

    login = app.test_client()
    assert login.post('/login', data={
        'username': 'resetme', 'password': 'Str0ng!BrandNew1!'
    }, follow_redirects=False).status_code == 302
    assert login.get('/dashboard').status_code == 200


def test_reset_invalidates_sessions_created_before_it(app, monkeypatch):
    _make_user(app)
    victim = app.test_client()
    assert victim.post('/login', data={
        'username': 'resetme', 'password': 'Str0ng!Passw0rd'
    }, follow_redirects=False).status_code == 302
    assert victim.get('/dashboard').status_code == 200

    _, sent = _request_reset(app, monkeypatch)
    raw = _token_from(sent)
    changer = app.test_client()
    changer.post(f'/reset-password/{raw}', data={
        'new_password': 'Str0ng!AfterReset2!',
        'confirm_password': 'Str0ng!AfterReset2!',
    })
    # The old session's auth_version no longer matches.
    bounced = victim.get('/dashboard')
    assert bounced.status_code == 302
    assert '/login' in bounced.headers['Location']


def test_unknown_email_does_not_disclose_accounts(app, monkeypatch):
    sent = []
    monkeypatch.setattr('app.routes.auth.send_email',
                        lambda *a, **kw: sent.append((a, kw)))
    response = app.test_client().post('/forgot-password', data={
        'email': 'nobody@example.com'}, follow_redirects=True)
    assert 'If that address has an account' in response.get_data(as_text=True)
    assert sent == []
    with app.app_context():
        assert AuthToken.query.count() == 0


def test_expired_token_cannot_reset_password(app):
    uid = _make_user(app)
    with app.app_context():
        from app.auth_tokens import issue_token
        raw = issue_token(User.query.get(uid), 'password_reset')
        token = AuthToken.query.one()
        token.expires_at = datetime.utcnow() - timedelta(minutes=1)
        db.session.commit()

    client = app.test_client()
    expired = client.get(f'/reset-password/{raw}', follow_redirects=True)
    assert 'invalid or has expired' in expired.get_data(as_text=True)
    posted = client.post(f'/reset-password/{raw}', data={
        'new_password': 'Str0ng!NeverWorks3!',
        'confirm_password': 'Str0ng!NeverWorks3!',
    }, follow_redirects=True)
    assert 'invalid or has expired' in posted.get_data(as_text=True)
    with app.app_context():
        assert User.query.get(uid).check_password('Str0ng!Passw0rd')


def test_password_complexity_and_rate_limit_enforced(app, monkeypatch):
    uid = _make_user(app)
    _, sent = _request_reset(app, monkeypatch)
    raw = _token_from(sent)
    client = app.test_client()
    weak = client.post(f'/reset-password/{raw}', data={
        'new_password': 'simple', 'confirm_password': 'simple'})
    assert weak.status_code == 200
    with app.app_context():
        assert AuthToken.query.one().used_at is None

    with app.app_context():
        from app.auth_tokens import TooManyTokens, issue_token
        user = User.query.get(uid)
        # One token was already issued by the earlier request; two more reach
        # the cap, and the fourth attempt is refused.
        for _ in range(2):
            issue_token(user, 'password_reset', max_recent=3)
        from pytest import raises
        with raises(TooManyTokens):
            issue_token(user, 'password_reset', max_recent=3)
