"""Regression tests for the 2026-12 review findings."""
import os
import ssl
import subprocess
import sys
from datetime import datetime, timedelta
from email.message import EmailMessage

import pytest
from sqlalchemy import func

from app import db
from app.models import (Case, CaseState, CaseType, Comment, EmailLog, Group,
                        KnowledgeArticle, OrgSetting, SLAEvent, User)


PASSWORD = 'Str0ng!Passw0rd'


def _make_user(app, username, *, staff=False, admin=False, group_ids=()):
    with app.app_context():
        user = User(username=username, email=f'{username}@example.com',
                    is_staff=staff, is_admin=admin,
                    email_verified_at=datetime.utcnow())
        user.set_password(PASSWORD)
        db.session.add(user)
        db.session.commit()
        for gid in group_ids:
            user.groups.append(Group.query.get(gid))
        db.session.commit()
        return user.id


def _login(app, username):
    client = app.test_client()
    response = client.post('/login', data={
        'username': username, 'password': PASSWORD}, follow_redirects=True)
    assert response.status_code == 200
    return client


def _case(app, *, user_id, group_id=None, assigned_to_id=None, **kwargs):
    with app.app_context():
        values = dict(
            title='Review case', description='Review description text',
            user_id=user_id, assignment_group_id=group_id,
            assigned_to_id=assigned_to_id, status='open',
            case_type='Technical', category='Software')
        values.update(kwargs)
        case = Case(**values)
        db.session.add(case)
        db.session.commit()
        return case.id


def test_inline_admin_confirm_does_not_interpolate_usernames(staff_client, app):
    with app.app_context():
        user = User(username='<img src=x onerror=alert(1)>',
                    email='xss@example.com')
        user.set_password(PASSWORD)
        db.session.add(user)
        db.session.commit()
        group = Group.query.filter_by(name='Triage').first()
        group.users.append(user)
        db.session.commit()
        gid = group.id
    users_page = staff_client.get('/admin/users').get_data(as_text=True)
    assert 'confirm(\'Disable this user?' in users_page
    assert "confirm('Disable <img" not in users_page
    group_page = staff_client.get(f'/admin/groups/{gid}').get_data(as_text=True)
    assert 'confirm(\'Remove this user from the group?' in group_page
    assert "confirm('Remove <img" not in group_page


def test_username_validator_rejects_markup(app):
    client = app.test_client()
    response = client.post('/register', data={
        'username': '<script>alert(1)</script>', 'email': 'bad@example.com',
        'password': PASSWORD}, follow_redirects=True)
    assert response.status_code == 200
    assert 'Username may only use' in response.get_data(as_text=True)
    with app.app_context():
        assert User.query.filter(func.lower(User.email) == 'bad@example.com').first() is None


def test_non_admin_staff_cannot_act_across_groups(staff_client, app):
    with app.app_context():
        staffadmin = User.query.filter_by(username='staffadmin').first()
        group_a = Group(name='Group A')
        group_b = Group(name='Group B')
        db.session.add_all([group_a, group_b])
        db.session.commit()
        a_id, b_id = group_a.id, group_b.id
        customer = User(username='customer', email='customer@example.com')
        customer.set_password(PASSWORD)
        customer.email_verified_at = datetime.utcnow()
        db.session.add(customer)
        db.session.commit()
        customer_id = customer.id
    staff_a_id = _make_user(app, 'staffa', staff=True, group_ids=[a_id])
    staff_b_id = _make_user(app, 'staffb', staff=True, group_ids=[b_id])
    cid = _case(app, user_id=customer_id, group_id=b_id,
                assigned_to_id=staff_b_id, title='Other group secret')

    client = _login(app, 'staffa')
    assert client.get(f'/case/{cid}').status_code == 302
    assert f'/case/{cid}' not in client.get(
        '/cases?q=Other+group+secret').get_data(as_text=True)
    client.post(f'/case/{cid}/assign', data={'assigned_to': staff_a_id})
    client.post(f'/case/{cid}/resolve', data={'resolve_reason': 'x'})
    client.post(f'/case/{cid}/take')
    with app.app_context():
        case = Case.query.get(cid)
        assert case.assigned_to_id == staff_b_id
        assert case.status == 'open'
    assert staffadmin is not None


def test_unauthorized_inbound_sender_is_quarantined(staff_client, app):
    from app.inbound_mail import process_message
    with app.app_context():
        owner = User.query.filter_by(username='staffadmin').first()
        case = Case(title='Inbound auth case', description='d',
                    user_id=owner.id,
                    submitted_for_email='customer@example.com')
        db.session.add(case)
        db.session.commit()
        cid = case.id
    msg = EmailMessage()
    msg['Subject'] = f'[Case #{cid}] Re: Help'
    msg['From'] = 'attacker@example.com'
    msg['To'] = 'support@example.com'
    msg['Message-ID'] = '<unauthorized-1@example.com>'
    msg.set_content('Injected reply')
    with app.app_context():
        result = process_message(msg.as_bytes())
        assert result['status'] == 'unauthorized'
        assert Comment.query.filter_by(case_id=cid).count() == 0
        log = EmailLog.query.filter_by(message_id='<unauthorized-1@example.com>').one()
        assert log.case_id is None
        assert 'not authorized' in log.error


def test_starttls_uses_verifying_context(staff_client, app, monkeypatch):
    from app.email import send_email_result
    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            captured['host'] = host

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context=None):
            captured['context'] = context

        def login(self, username, password):
            pass

        def send_message(self, message):
            pass

    monkeypatch.setattr('app.email.smtplib.SMTP', FakeSMTP)
    with app.app_context():
        org = OrgSetting.get()
        org.smtp_server = 'smtp.example.com'
        org.smtp_port = 587
        org.smtp_use_tls = True
        db.session.commit()
        delivered, status = send_email_result('to@example.com', 'Subject', 'Body')
    assert (delivered, status) == (True, 'sent')
    ctx = captured['context']
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


def test_sla_pause_subtracts_only_business_time(staff_client, app):
    from app.business_hours import org_business_hours_elapsed
    from app.sla import _sla_elapsed_hours
    start = datetime(2025, 1, 8, 9, 0, 0)   # Wednesday
    paused = datetime(2025, 1, 10, 16, 0, 0)  # Friday
    now = datetime(2025, 1, 13, 10, 0, 0)   # Monday
    with app.app_context():
        org = OrgSetting.get()
        org.business_hours_start = 6
        org.business_hours_end = 18
        org.business_hours_days = 'Mon,Tue,Wed,Thu,Fri'
        org.business_timezone = 'UTC'
        db.session.commit()
        case = Case(title='Paused', description='d', user_id=1,
                    sla_started_at=start, sla_paused_at=paused,
                    sla_total_paused_seconds=0)
        elapsed = _sla_elapsed_hours(case, now=now)
        expected = (org_business_hours_elapsed(start, now)
                    - org_business_hours_elapsed(paused, now))
    assert elapsed == pytest.approx(expected)
    assert elapsed > 20.0


def test_duplicate_warnings_are_scoped_to_visible_cases(staff_client, app):
    from app.routes.cases import _find_duplicate_cases
    owner_id = _make_user(app, 'dupowner')
    other_id = _make_user(app, 'dupother')
    admin_id = _make_user(app, 'dupadmin', staff=True, admin=True)
    title = 'Confidential Billing Outage Alpha'
    desc = 'Detailed confidential billing outage description alpha'
    _case(app, user_id=owner_id, title=title, description=desc)
    with app.app_context():
        owner = User.query.get(owner_id)
        other = User.query.get(other_id)
        admin = User.query.get(admin_id)
        assert _find_duplicate_cases(title, desc, user=other) == []
        assert len(_find_duplicate_cases(title, desc, user=owner)) == 1
        assert len(_find_duplicate_cases(title, desc, user=admin)) == 1


def test_resolve_marks_system_comment_and_records_elapsed_sla(staff_client, app):
    with app.app_context():
        staffadmin = User.query.filter_by(username='staffadmin').first()
        customer = User(username='resolvecustomer', email='rc@example.com')
        customer.set_password(PASSWORD)
        customer.email_verified_at = datetime.utcnow()
        db.session.add(customer)
        db.session.commit()
        cid = _case(app, user_id=customer.id, group_id=Group.query.filter_by(
            name='Triage').first().id, assigned_to_id=staffadmin.id,
            sla_started_at=datetime(2026, 3, 2, 9, 0, 0),
            sla_target_hours_snapshot=48)

    response = staff_client.post(f'/case/{cid}/resolve',
                                 data={'resolve_reason': 'Fixed it'})
    assert response.status_code == 302
    with app.app_context():
        comment = Comment.query.filter_by(case_id=cid, is_system=True).one()
        assert 'Fixed it' in comment.content
        stop = SLAEvent.query.filter_by(case_id=cid,
                                        event_type='sla_stopped').one()
        assert '0.00 business hours' not in stop.details
        resolved_date = Case.query.get(cid).resolved_date
    staff_client.post(f'/case/{cid}/resolve',
                      data={'resolve_reason': 'Again'})
    with app.app_context():
        assert Comment.query.filter_by(case_id=cid).count() == 1
        assert Case.query.get(cid).resolved_date == resolved_date


def test_bad_dates_and_bulk_state_ids_do_not_500(staff_client, app):
    assert staff_client.get(
        '/dashboard?date_from=not-a-date&date_to=2026-99-99').status_code == 200
    with app.app_context():
        user = User.query.filter_by(username='staffadmin').first()
        case = Case(title='Bad state', description='d',
                    user_id=user.id, status='open',
                    state_id=CaseState.query.filter_by(name='New').first().id)
        db.session.add(case)
        db.session.commit()
        cid = case.id
        initial_state = case.state_id
        hidden = CaseState(name='Hidden State', sort_order=19, hidden=True)
        db.session.add(hidden)
        db.session.commit()
        hidden_id = hidden.id

    for state_id in (999999, hidden_id):
        response = staff_client.post('/bulk-action', data={
            'action': 'change_state', 'case_ids': [cid],
            'state_id': state_id, 'reason': 'Try'})
        assert response.status_code == 302
        with app.app_context():
            assert Case.query.get(cid).state_id == initial_state


def test_security_headers_and_hsts_only_on_https(client):
    response = client.get('/login')
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert response.headers['X-Frame-Options'] == 'DENY'
    assert 'Content-Security-Policy' in response.headers
    assert 'frame-ancestors' in response.headers['Content-Security-Policy']
    assert 'Strict-Transport-Security' not in response.headers
    secure = client.get('/login', base_url='https://localhost')
    assert 'Strict-Transport-Security' in secure.headers


def test_knowledge_source_case_hidden_from_unauthorized_viewer(
        plain_client, app):
    with app.app_context():
        owner = User(username='kbowner', email='kbowner@example.com',
                     is_staff=True, email_verified_at=datetime.utcnow())
        owner.set_password(PASSWORD)
        db.session.add(owner)
        db.session.commit()
        secret = Case(title='Confidential Source Case XYZ', description='d',
                      user_id=owner.id)
        db.session.add(secret)
        db.session.commit()
        article = KnowledgeArticle(
            title='Public article', body='Safe public body', is_published=True,
            created_by_id=owner.id, source_case_id=secret.id)
        db.session.add(article)
        db.session.commit()
        aid = article.id
        source_title = secret.title
    body = plain_client.get(f'/knowledge/{aid}').get_data(as_text=True)
    assert 'Safe public body' in body
    assert source_title not in body


def test_backup_script_rejects_missing_database(tmp_path):
    env = os.environ.copy()
    env['DB_PATH'] = str(tmp_path / 'missing.db')
    env['BACKUP_DIR'] = str(tmp_path / 'backups')
    result = subprocess.run(
        [sys.executable, 'scripts/backup.py'], env=env,
        capture_output=True, text=True)
    assert result.returncode != 0
    assert not (tmp_path / 'missing.db').exists()
    backup_dir = tmp_path / 'backups'
    if backup_dir.exists():
        assert not any(backup_dir.iterdir())


def test_business_hours_reject_end_before_start(app):
    from wtforms.validators import ValidationError
    from app.forms import GroupForm, OrgSettingsForm
    with app.test_request_context():
        for form in (GroupForm(), OrgSettingsForm()):
            form.business_hours_start.data = 18
            form.business_hours_end.data = 6
            with pytest.raises(ValidationError, match='after business hours start'):
                form.validate_business_hours_end(form.business_hours_end)
