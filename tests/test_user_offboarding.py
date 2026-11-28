"""M13 — user offboarding and safe group deletion.

A disabled account must lose access immediately, its open work must move to an
active colleague, and deleting a group referenced by cases must not surface as
an FK 500. These tests exercise the real routes and the migrated schema.
"""


def _make_user(app, username, *, is_staff=False, is_admin=False, password='Str0ng!Passw0rd!'):
    from app import db
    from app.models import User

    with app.app_context():
        user = User(username=username, email=f'{username}@example.com',
                    is_staff=is_staff, is_admin=is_admin)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user.id


def _make_group(app, name):
    from app import db
    from app.models import Group

    with app.app_context():
        group = Group(name=name)
        db.session.add(group)
        db.session.commit()
        return group.id


def _make_cases(app, user_id, group_id, status='open', deleted=False):
    from datetime import datetime

    from app import db
    from app.models import Case

    with app.app_context():
        case = Case(title=f'{status} case', description='d', user_id=user_id,
                    assigned_to_id=user_id, assignment_group_id=group_id,
                    ola_group_id=group_id, status=status,
                    deleted_at=datetime.utcnow() if deleted else None)
        db.session.add(case)
        db.session.commit()
        return case.id


def _login(client, username, password='Str0ng!Passw0rd!'):
    return client.post('/login', data={'username': username, 'password': password},
                       follow_redirects=True)


# ---------------------------------------------------------------------------
# login blocking
# ---------------------------------------------------------------------------

def test_disabled_user_cannot_log_in(staff_client, app):
    anonymous = app.test_client()
    uid = _make_user(app, 'departing', is_staff=True)
    staff_client.post(f'/admin/users/{uid}/deactivate', follow_redirects=True)

    response = _login(anonymous, 'departing')
    assert b'disabled' in response.data.lower()
    with anonymous.session_transaction() as session:
        assert '_user_id' not in session


def test_existing_session_is_invalidated_immediately(staff_client, app):
    anonymous = app.test_client()
    uid = _make_user(app, 'alreadyhere')
    assert _login(anonymous, 'alreadyhere').status_code == 200
    with anonymous.session_transaction() as session:
        assert session.get('_user_id') == str(uid)

    staff_client.post(f'/admin/users/{uid}/deactivate', follow_redirects=True)
    # Flask-Login keeps the raw cookie key but `load_user()` now returns None,
    # so protected pages must bounce the request back to the login view.
    protected = anonymous.get('/admin/users')
    assert protected.status_code == 302
    assert '/login' in protected.headers['Location']


def test_mfa_step_rejects_disabled_account(staff_client, app):
    from app.models import User

    uid = _make_user(app, 'mfauser')
    with app.app_context():
        user = User.query.get(uid)
        # Any non-empty secret puts login into the two-factor step; no valid
        # code is needed to prove the account check happens first.
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        from app import db
        db.session.commit()

    anonymous = app.test_client()
    staff_client.post(f'/admin/users/{uid}/deactivate', follow_redirects=True)
    with anonymous.session_transaction() as session:
        session['mfa_user_id'] = uid
    response = anonymous.post('/login/two-factor', data={'code': '000000'},
                              follow_redirects=True)
    assert b'disabled' in response.data.lower()
    with anonymous.session_transaction() as session:
        assert 'mfa_user_id' not in session


# ---------------------------------------------------------------------------
# offboarding workflow
# ---------------------------------------------------------------------------

def test_deactivation_reassigns_only_open_cases(staff_client, app):
    replacement = _make_user(app, 'successor', is_staff=True)
    departing = _make_user(app, 'leaving', is_staff=True)
    group = _make_group(app, 'Support')
    open_case = _make_cases(app, departing, group, status='open')
    resolved_case = _make_cases(app, departing, group, status='resolved')
    deleted_case = _make_cases(app, departing, group, status='open', deleted=True)

    response = staff_client.post(
        f'/admin/users/{departing}/deactivate',
        data={'reassign_to': replacement}, follow_redirects=True)
    assert response.status_code == 200

    with app.app_context():
        from app.models import AuditLog, Case, User

        assert Case.query.get(open_case).assigned_to_id == replacement
        assert Case.query.get(resolved_case).assigned_to_id == departing
        assert Case.query.get(deleted_case).assigned_to_id == departing
        user = User.query.get(departing)
        assert user.is_active is False and user.disabled_at is not None
        assert user.groups == []
        entry = AuditLog.query.filter_by(action='user_deactivate',
                                         target_id=departing).first()
        assert entry is not None and 'leaving' in entry.details
        assert 'reassigned=1' in entry.details


def test_deactivation_without_target_unassigns(staff_client, app):
    departing = _make_user(app, 'notarget', is_staff=True)
    case_id = _make_cases(app, departing, _make_group(app, 'Ops'))
    staff_client.post(f'/admin/users/{departing}/deactivate', follow_redirects=True)
    with app.app_context():
        from app.models import Case
        assert Case.query.get(case_id).assigned_to_id is None


def test_cannot_disable_self_or_last_admin(staff_client, app):
    with app.app_context():
        from app.models import User
        self_id = User.query.filter_by(username='staffadmin').first().id
    response = staff_client.post(f'/admin/users/{self_id}/deactivate',
                                 follow_redirects=True)
    assert b'cannot deactivate your own' in response.data.lower()
    with app.app_context():
        from app.models import User
        assert User.query.get(self_id).is_active is True

    helper = _make_user(app, 'helperadmin', is_admin=True)
    response = staff_client.post(f'/admin/users/{helper}/deactivate',
                                 follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        from app.models import User
        assert User.query.get(helper).is_active is False
        assert User.query.get(self_id).is_active is True


def test_reactivation_restores_access(staff_client, app):
    anonymous = app.test_client()
    uid = _make_user(app, 'returning')
    staff_client.post(f'/admin/users/{uid}/deactivate', follow_redirects=True)
    staff_client.post(f'/admin/users/{uid}/reactivate', follow_redirects=True)
    with app.app_context():
        from app.models import User
        assert User.query.get(uid).is_active is True
        assert User.query.get(uid).disabled_at is None
    response = _login(anonymous, 'returning')
    assert b'disabled' not in response.data.lower()
    with anonymous.session_transaction() as session:
        assert session.get('_user_id') == str(uid)


def test_disabled_filter_and_detail_page(staff_client, app):
    active = _make_user(app, 'stillhere', is_staff=True)
    disabled = _make_user(app, 'gone', is_staff=True)
    staff_client.post(f'/admin/users/{disabled}/deactivate', follow_redirects=True)

    active_page = staff_client.get('/admin/users?status=active')
    disabled_page = staff_client.get('/admin/users?status=disabled')
    assert b'stillhere' in active_page.data and b'gone' not in active_page.data
    assert b'gone' in disabled_page.data and b'stillhere' not in disabled_page.data
    detail = staff_client.get(f'/admin/users/{disabled}')
    assert b'Disabled' in detail.data
    assert b'Reactivate Account' in detail.data
    assert active is not None


# ---------------------------------------------------------------------------
# group deletion with references
# ---------------------------------------------------------------------------

def test_group_delete_requires_reassignment_for_referenced_group(staff_client, app):
    owner = _make_user(app, 'owner', is_staff=True)
    old_group = _make_group(app, 'OldTeam')
    new_group = _make_group(app, 'NewTeam')
    case_id = _make_cases(app, owner, old_group)

    blocked = staff_client.post(f'/admin/groups/{old_group}/delete',
                                follow_redirects=True)
    assert b'choose a different group' in blocked.data.lower()
    with app.app_context():
        from app.models import Group
        assert Group.query.get(old_group) is not None

    detail = staff_client.get(f'/admin/groups/{old_group}')
    assert b'referenced by historical records' in detail.data

    done = staff_client.post(
        f'/admin/groups/{old_group}/delete',
        data={'reassign_group_id': new_group}, follow_redirects=True)
    assert done.status_code == 200
    with app.app_context():
        from app.models import Case, Group

        assert Group.query.get(old_group) is None
        case = Case.query.get(case_id)
        assert case.assignment_group_id == new_group
        assert case.ola_group_id == new_group


def test_unreferenced_group_still_deletes(staff_client, app):
    group_id = _make_group(app, 'EmptyTeam')
    response = staff_client.post(f'/admin/groups/{group_id}/delete',
                                 follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        from app.models import Group
        assert Group.query.get(group_id) is None
