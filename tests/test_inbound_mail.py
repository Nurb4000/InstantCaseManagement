"""H15 — env-gated inbound mail routing, dedupe and mailbox polling."""
from email.message import EmailMessage

import pytest

from app import db
from app.inbound_mail import (is_enabled, parse_inbound_message, poll_once,
                              process_message)
from app.models import Attachment, AuditLog, Case, Comment, EmailLog, User


def _message(subject, sender='customer@example.com', body='Please add detail',
             message_id='<inbound-1@example.com>', in_reply_to=None,
             attachment=None):
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = sender
    msg['To'] = 'support@example.com'
    msg['Message-ID'] = message_id
    if in_reply_to:
        msg['In-Reply-To'] = in_reply_to
    msg.set_content(body)
    if attachment:
        name, payload = attachment
        msg.add_attachment(payload, maintype='text', subtype='plain',
                           filename=name)
    return msg.as_bytes()


def _case(app, title='Inbound case'):
    with app.app_context():
        user = User.query.filter_by(username='staffadmin').one()
        case = Case(title=title, description='d', user_id=user.id,
                    submitted_for_email='customer@example.com')
        db.session.add(case)
        db.session.commit()
        return case.id


def test_subject_tag_routes_reply_to_case(staff_client, app, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    cid = _case(app)
    raw = _message(f'[Case #{cid}] Re: Help',
                   attachment=('reply.txt', b'attachment body'))

    with app.app_context():
        result = process_message(raw)
    assert result['status'] == 'created'
    assert result['case_id'] == cid
    assert result['attachments'] == ['reply.txt']

    with app.app_context():
        comment = Comment.query.filter_by(case_id=cid).one()
        assert comment.content == 'Please add detail'
        assert comment.is_internal is False
        log = EmailLog.query.filter_by(direction='inbound').one()
        assert log.case_id == cid
        assert log.sender == 'customer@example.com'
        assert log.status == 'received'
        assert log.message_id == '<inbound-1@example.com>'
        attachment = Attachment.query.filter_by(case_id=cid).one()
        assert attachment.filename == 'reply.txt'
        assert attachment.size_bytes == len(b'attachment body')
        assert AuditLog.query.filter_by(
            action='case_inbound_email').count() == 1
        body = staff_client.get(f'/case/{cid}').get_data(as_text=True)
        assert 'Inbound' in body
        assert 'customer@example.com' in body
        assert 'Please add detail' in body


def test_in_reply_to_routes_to_outgoing_case(staff_client, app):
    cid = _case(app, 'Threaded case')
    with app.app_context():
        db.session.add(EmailLog(
            recipient='customer@example.com', subject='Help',
            body='Original', case_id=cid, direction='outgoing',
            status='sent', message_id='<out-123@example.com>'))
        db.session.commit()

    raw = _message('Re: Help', message_id='<inbound-2@example.com>',
                   in_reply_to='<out-123@example.com>')
    with app.app_context():
        result = process_message(raw)
    assert result['status'] == 'created'
    assert result['case_id'] == cid


def test_duplicate_message_id_is_processed_once(staff_client, app):
    cid = _case(app, 'Dedupe case')
    raw = _message(f'[Case #{cid}] Re: Help',
                   message_id='<inbound-3@example.com>')
    with app.app_context():
        assert process_message(raw)['status'] == 'created'
        assert process_message(raw)['status'] == 'duplicate'
    with app.app_context():
        assert Comment.query.filter_by(case_id=cid).count() == 1
        assert EmailLog.query.filter_by(
            message_id='<inbound-3@example.com>').count() == 1


def test_unrouted_and_malformed_messages_are_safe(app):
    with app.app_context():
        result = process_message(_message(
            'Question with no case', message_id='<inbound-4@example.com>'))
    assert result['status'] == 'unrouted'
    with app.app_context():
        log = EmailLog.query.filter_by(message_id='<inbound-4@example.com>').one()
        assert log.case_id is None
        assert log.direction == 'inbound'
        assert Comment.query.count() == 0
    with pytest.raises(ValueError):
        process_message(b'')
    with pytest.raises(ValueError):
        parse_inbound_message(b'')


def test_poll_once_uses_imap_and_marks_processed_messages_seen(
        staff_client, app, monkeypatch):
    cid = _case(app, 'Polled case')
    raw = _message(f'[Case #{cid}] Re: Help',
                   message_id='<inbound-5@example.com>')
    stored = []

    class FakeIMAP:
        def __init__(self, host, port, timeout=None):
            assert host == 'imap.example.com'
            assert port == 993

        def login(self, username, password):
            assert (username, password) == ('user', 'secret')

        def select(self, mailbox):
            assert mailbox == 'INBOX'

        def search(self, charset, query):
            assert query == 'UNSEEN'
            return 'OK', [b'1']

        def fetch(self, number, spec):
            assert b'PEEK' in spec.encode()
            return 'OK', [(b'1 (RFC822 {42}', raw)]

        def store(self, number, command, flags):
            stored.append((number, command, flags))

        def close(self):
            pass

        def logout(self):
            pass

    monkeypatch.setenv('INBOUND_MAIL_ENABLED', '1')
    monkeypatch.setenv('IMAP_HOST', 'imap.example.com')
    monkeypatch.setenv('IMAP_USERNAME', 'user')
    monkeypatch.setenv('IMAP_PASSWORD', 'secret')
    monkeypatch.setattr('app.inbound_mail.imaplib.IMAP4_SSL', FakeIMAP)
    assert is_enabled() is True

    with app.app_context():
        poll_once()
        assert Comment.query.filter_by(case_id=cid).count() == 1
    assert stored == [(b'1', '+FLAGS', '(\\Seen)')]


def test_poller_is_disabled_by_default(app, monkeypatch):
    monkeypatch.delenv('INBOUND_MAIL_ENABLED', raising=False)
    assert is_enabled() is False
    with app.app_context(), pytest.raises(RuntimeError, match='disabled'):
        poll_once()
