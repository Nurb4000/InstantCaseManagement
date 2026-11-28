"""H10 — TOTP recovery codes and the audited admin override."""
import base64

from app import db
from app.models import AuditLog, RecoveryCode, User
from app.recovery_codes import generate_codes, hash_code, normalize

_SECRET = base64.b32encode(b'abcdefghijklmnop').decode()
_PASSWORD = 'Str0ng!Passw0rd!'


def _user(app, username, *, is_admin=False):
    with app.app_context():
        user = User(username=username, email=f'{username}@example.com',
                    is_admin=is_admin, totp_secret=_SECRET)
        user.set_password(_PASSWORD)
        db.session.add(user)
        db.session.commit()
        return user.id


def _at_mfa(client, username):
    response = client.post('/login', data={'username': username,
                                           'password': _PASSWORD},
                           follow_redirects=False)
    assert response.headers['Location'].endswith('/login/two-factor')


def test_codes_are_hashed_single_use_and_accept_dashes(app):
    uid = _user(app, 'recoveryone')
    with app.app_context():
        codes = generate_codes(User.query.get(uid))
        assert len(codes) == 10
        row = RecoveryCode.query.first()
        assert row.code_hash != codes[0]
        assert row.code_hash == hash_code(codes[0])

    client = app.test_client()
    _at_mfa(client, 'recoveryone')
    # Dashes/spaces/case are normalized; the code still redeems once.
    displayed = f'{codes[0][:5]}-{codes[0][5:]}'
    assert client.post('/login/two-factor', data={'code': displayed},
                       follow_redirects=False).status_code == 302
    assert client.get('/dashboard').status_code == 200

    with app.app_context():
        assert RecoveryCode.query.filter_by(user_id=uid, used_at=None).count() == 9

    # A fresh login cannot reuse the same code.
    reuse = app.test_client()
    _at_mfa(reuse, 'recoveryone')
    assert reuse.post('/login/two-factor', data={'code': codes[0]},
                      follow_redirects=True).status_code == 200
    assert reuse.get('/dashboard').status_code == 302

    again = app.test_client()
    _at_mfa(again, 'recoveryone')
    assert again.post('/login/two-factor', data={'code': codes[1]},
                      follow_redirects=False).status_code == 302
    assert again.get('/dashboard').status_code == 200


def test_regeneration_requires_password_and_replaces_old_codes(app):
    uid = _user(app, 'recoverytwo')
    with app.app_context():
        old = generate_codes(User.query.get(uid))

    from app import totp
    client = app.test_client()
    client.post('/login', data={'username': 'recoverytwo', 'password': _PASSWORD})
    client.post('/login/two-factor', data={'code': totp.totp_code(_SECRET)})

    bad = client.post('/settings/two-factor/recovery-codes',
                      data={'current_password': 'wrong'}, follow_redirects=True)
    assert 'incorrect' in bad.get_data(as_text=True).lower()
    with app.app_context():
        assert RecoveryCode.query.filter_by(user_id=uid, used_at=None).count() == 10

    good = client.post('/settings/two-factor/recovery-codes',
                       data={'current_password': _PASSWORD})
    html = good.get_data(as_text=True)
    assert 'Save Your Recovery Codes' in html
    new = [part for part in html.split('<code class="d-block p-2 border bg-light">')
           if '</code>' in part]
    new_codes = [part.split('</code>')[0].strip() for part in new]
    assert len(new_codes) == 10 and not set(new_codes) & set(old)

    with app.app_context():
        rows = RecoveryCode.query.filter_by(user_id=uid).all()
        assert len(rows) == 10
        assert all(row.code_hash != hash_code(old[0]) for row in rows)

    fresh = app.test_client()
    _at_mfa(fresh, 'recoverytwo')
    assert fresh.post('/login/two-factor', data={'code': old[0]},
                      follow_redirects=True).status_code == 200
    fresh2 = app.test_client()
    _at_mfa(fresh2, 'recoverytwo')
    assert fresh2.post('/login/two-factor', data={'code': new_codes[0]},
                       follow_redirects=False).status_code == 302


def test_admin_can_disable_two_factor_and_reset_clears_secret(app, staff_client):
    uid = _user(app, 'lostphone')
    with app.app_context():
        generate_codes(User.query.get(uid))

    page = staff_client.get(f'/admin/users/{uid}').get_data(as_text=True)
    assert 'Disable 2FA' in page
    result = staff_client.post(f'/admin/users/{uid}/disable-two-factor',
                               follow_redirects=True)
    assert result.status_code == 200
    with app.app_context():
        assert User.query.get(uid).totp_secret is None
        assert RecoveryCode.query.filter_by(user_id=uid).count() == 0
        assert AuditLog.query.filter_by(
            action='user_disable_two_factor', target_id=uid).count() == 1

    # An admin password reset also clears a bound authenticator.
    uid2 = _user(app, 'lostphone2')
    result = staff_client.post(
        f'/admin/users/{uid2}/reset-password',
        data={'new_password': 'Str0ng!NewPass9!',
              'confirm_password': 'Str0ng!NewPass9!'},
        follow_redirects=True)
    assert result.status_code == 200
    with app.app_context():
        assert User.query.get(uid2).totp_secret is None
        assert 'totp_cleared=True' in AuditLog.query.filter_by(
            action='user_reset_password', target_id=uid2).one().details


def test_normalize_helper():
    assert normalize(' ab-cd EF ') == 'ABCDEF'
    assert hash_code('AB-CD') == hash_code('abcd')
