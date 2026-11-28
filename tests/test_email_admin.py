"""M18/L6 — explicit mail delivery state, admin outbox/templates and crypto posture."""
import smtplib

from app import crypto, db
from app.email import send_email_result
from app.models import EmailLog, EmailTemplate, OrgSetting, User

PASSWORD = 'Str0ng!Passw0rd'


def _make_case(app, username='mailowner'):
    with app.app_context():
        user = User.query.filter_by(username=username).first()
        if user is None:
            user = User(username=username, email=f'{username}@example.com')
            user.set_password(PASSWORD)
            db.session.add(user)
            db.session.commit()
        from app.models import Case, Group, CaseState, CaseType
        group = Group.query.filter_by(name='Triage').first()
        if group is None:
            group = Group(name='Triage')
            db.session.add(group)
            db.session.commit()
        case = Case(title='Mail case', description='d', user_id=user.id,
                    assignment_group_id=group.id, status='open')
        db.session.add(case)
        db.session.commit()
        return case.id


def test_email_can_be_disabled(app, monkeypatch):
    monkeypatch.setenv('EMAIL_ENABLED', 'false')
    with app.app_context():
        delivered, status = send_email_result('to@example.com', 'Subject', 'Body')
    assert (delivered, status) == (False, 'disabled')
    with app.app_context():
        assert EmailLog.query.order_by(EmailLog.id.desc()).first().status == 'disabled'


def test_smtp_uses_timeout_and_retries(app, monkeypatch):
    with app.app_context():
        org = OrgSetting.get()
        org.smtp_server = 'mail.example.com'
        org.smtp_port = 587
        org.smtp_use_tls = False
        db.session.commit()
    calls = []

    class _SMTP:
        def __init__(self, server, port, timeout=None):
            calls.append(timeout)
            raise smtplib.SMTPConnectError(500, 'unreachable')

    monkeypatch.setattr(smtplib, 'SMTP', _SMTP)
    monkeypatch.setenv('SMTP_TIMEOUT_S', '7')
    monkeypatch.setenv('SMTP_MAX_RETRIES', '1')
    with app.app_context():
        delivered, status = send_email_result('to@example.com', 'Subject', 'Body')
    assert (delivered, status) == (False, 'failed')
    assert calls == [7, 7]
    with app.app_context():
        log = EmailLog.query.order_by(EmailLog.id.desc()).first()
        assert log.status == 'failed' and log.error == 'SMTPConnectError'


def test_admin_test_email_and_outbox(staff_client, app, monkeypatch):
    monkeypatch.delenv('EMAIL_ENABLED', raising=False)
    page = staff_client.get('/admin/email/test')
    assert page.status_code == 200

    response = staff_client.post('/admin/email/test', data={
        'recipient': 'ops@example.com', 'subject': 'Test', 'body': 'Hello',
    }, follow_redirects=True)
    assert response.status_code == 200
    assert 'Delivery status:' in response.get_data(as_text=True)
    assert 'logged' in response.get_data(as_text=True)

    outbox = staff_client.get('/admin/email/outbox?status=logged').get_data(
        as_text=True)
    assert 'ops@example.com' in outbox
    assert 'Resend' in outbox

    with app.app_context():
        log_id = EmailLog.query.order_by(EmailLog.id.desc()).first().id
    resent = staff_client.post(f'/admin/email/outbox/{log_id}/resend',
                               follow_redirects=True)
    assert 'Email resent' in resent.get_data(as_text=True)


def test_admin_email_templates_crud_preview_and_use(staff_client, app):
    created = staff_client.post('/admin/email/templates/create', data={
        'name': 'case_update', 'subject': 'Update on case {{ case_id }}',
        'body': 'Hello {{ recipient }}, {{ title }} is being handled.',
    }, follow_redirects=True)
    assert 'Email template created' in created.get_data(as_text=True)
    with app.app_context():
        template_id = EmailTemplate.query.filter_by(name='case_update').one().id

    preview = staff_client.get(
        f'/admin/email/templates/{template_id}/preview').get_data(as_text=True)
    assert 'Update on case 123' in preview
    assert 'Example case is being handled.' in preview

    cid = _make_case(app)
    sent = staff_client.post(f'/case/{cid}/email-customer', data={
        'email_template': str(template_id),
    }, follow_redirects=True)
    assert 'was logged locally' in sent.get_data(as_text=True)
    with app.app_context():
        log = EmailLog.query.order_by(EmailLog.id.desc()).first()
        assert log.subject.startswith('[Case #')
        assert 'Update on case' in log.subject
        assert 'is being handled' in log.body

    edited = staff_client.post(
        f'/admin/email/templates/{template_id}/edit', data={
            'name': 'case_update', 'subject': 'New subject',
            'body': 'New body',
        }, follow_redirects=True)
    assert 'Email template updated' in edited.get_data(as_text=True)

    deleted = staff_client.post(
        f'/admin/email/templates/{template_id}/delete', follow_redirects=True)
    assert 'Email template deleted' in deleted.get_data(as_text=True)
    with app.app_context():
        assert EmailTemplate.query.count() == 0


def test_encryption_required_fails_closed(staff_client, app, monkeypatch):
    monkeypatch.setenv('SMTP_ENCRYPTION_REQUIRED', '1')
    monkeypatch.delenv('SMTP_ENCRYPTION_KEY', raising=False)
    page = staff_client.post('/admin/settings', data={
        'business_hours_start': 6, 'business_hours_end': 18,
        'business_hours_days': ['Mon'], 'business_timezone': 'UTC',
        'smtp_password': 'SuperSecret',
    }, follow_redirects=True)
    assert 'SMTP_ENCRYPTION_KEY is missing' in page.get_data(as_text=True)
    monkeypatch.setenv('SMTP_ENCRYPTION_KEY', crypto.Fernet.generate_key().decode())
    token = crypto.encrypt_plaintext('SuperSecret')
    assert token != 'SuperSecret'
    assert crypto.decrypt_or_plain(token) == 'SuperSecret'

    monkeypatch.setenv('SMTP_ENCRYPTION_KEY', crypto.Fernet.generate_key().decode())
    try:
        crypto.decrypt_or_plain(token)
    except RuntimeError as exc:
        assert 'rotated key' in str(exc)
    else:
        raise AssertionError('key rotation must fail closed when required')
