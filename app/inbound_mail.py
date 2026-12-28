"""H15: env-gated inbound mail scaffolding.

A separate worker (``inbound_mail_worker.py``) polls one IMAP mailbox and turns
replies into case comments. Messages are routed by an explicit ``[Case #N]``
subject tag or by ``In-Reply-To``/``References`` against Message-IDs recorded
for outgoing mail. Every processed message is stored once as an
``EmailLog(direction='inbound')`` row, keyed by its RFC Message-ID.

Nothing runs unless ``INBOUND_MAIL_ENABLED=1`` and the worker is started.
"""
import hashlib
import html
import imaplib
import logging
import os
import re
import time
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr

from flask import current_app
from sqlalchemy import func

from app import db
from app.attachments import save_attachment_payload
from app.audit import log_audit
from app.models import Case, Comment, EmailLog, InboundReview, User

logger = logging.getLogger(__name__)

CASE_TAG_RE = re.compile(r'\[\s*Case\s*#?\s*(\d+)\s*\]', re.IGNORECASE)
MAX_ATTACHMENTS = int(os.environ.get('INBOUND_MAX_ATTACHMENTS', '5'))


def _env_flag(name, default=False):
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def _env_int(name, default, minimum=1, maximum=86400):
    try:
        return max(minimum, min(maximum, int(os.environ.get(name, default))))
    except (TypeError, ValueError):
        return default


def is_enabled():
    return _env_flag('INBOUND_MAIL_ENABLED', False)


def poll_interval():
    return _env_int('INBOUND_POLL_INTERVAL_S', 60)


def _text_part(message, content_type):
    for part in message.walk():
        if part.is_multipart():
            continue
        if part.get_content_type() == content_type \
                and part.get_content_disposition() != 'attachment':
            payload = part.get_content()
            if isinstance(payload, bytes):
                payload = payload.decode('utf-8', 'replace')
            return payload
    return None


def _plain_body(message):
    body = _text_part(message, 'text/plain')
    if body is not None:
        return body.strip()
    html_body = _text_part(message, 'text/html')
    if html_body is None:
        return ''
    text = re.sub(r'(?is)<(script|style).*?</\1>', ' ', html_body)
    text = re.sub(r'(?s)<[^>]+>', ' ', text)
    return html.unescape(text).strip()


def parse_inbound_message(raw):
    """Parse raw RFC822 bytes into a documented, dependency-free dict."""
    if not raw:
        raise ValueError('Empty message')
    message = BytesParser(policy=policy.default).parsebytes(raw)
    message_id = (message.get('Message-ID') or '').strip()
    if not message_id:
        digest = hashlib.sha256(raw).hexdigest()[:32]
        message_id = f'<inbound-{digest}@instantcasemanagement.local>'
    subject = str(message.get('Subject') or '(no subject)')
    sender = parseaddr(str(message.get('From') or ''))[1]
    recipients = []
    for header in ('To', 'Cc', 'Delivered-To', 'X-Original-To', 'Reply-To'):
        values = message.get_all(header) or []
        recipients.extend(str(v) for v in values)
    tag = CASE_TAG_RE.search(subject)
    attachments = []
    for part in message.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if not filename:
            continue
        payload = part.get_payload(decode=True)
        if payload:
            attachments.append((filename, payload))
    return {
        'message_id': message_id,
        'subject': subject,
        'sender': sender,
        'body': _plain_body(message),
        'case_id': int(tag.group(1)) if tag else None,
        'in_reply_to': str(message.get('In-Reply-To') or ''),
        'references': str(message.get('References') or ''),
        'recipients': recipients,
        'attachments': attachments,
    }


def _thread_ids(parsed):
    ids = [parsed['in_reply_to']]
    ids.extend(parsed['references'].split())
    return {part.strip('<> ') for part in ids if part.strip('<> ')}


def resolve_case(parsed):
    """Route by per-case reply token first, then subject tag or thread ID."""
    from app.reply_tokens import token_from_recipients
    token = token_from_recipients(parsed.get('recipients'))
    if token:
        case = Case.query.filter_by(reply_token=token).first()
        if case is not None and case.deleted_at is None:
            return case
    if parsed['case_id']:
        case = Case.query.get(parsed['case_id'])
        if case is not None and case.deleted_at is None:
            return case
        return None

    ids = _thread_ids(parsed)
    if not ids:
        return None
    for log in (EmailLog.query
                .filter(EmailLog.message_id.isnot(None),
                        EmailLog.case_id.isnot(None))
                .order_by(EmailLog.sent_date.desc()).all()):
        if log.message_id.strip('<> ') in ids:
            case = Case.query.get(log.case_id)
            if case is not None and case.deleted_at is None:
                return case
    return None


def _sender_is_authorized(case, sender):
    """Only the case customer or an active staff participant may reply."""
    address = (sender or '').strip().lower()
    if not address:
        return False
    customer = (case.customer_email or '').strip().lower()
    if customer and address == customer:
        return True
    user = User.query.filter(func.lower(User.email) == address).first()
    if user is None or not user.is_active or not user.is_staff:
        return False
    if case.assigned_to_id == user.id:
        return True
    if case.assignment_group_id:
        group = case.assignment_group
        if group is not None:
            if group.manager_id == user.id:
                return True
            if any(member.id == user.id for member in group.users):
                return True
    return False


def _comment_author(case, sender):
    if sender:
        user = User.query.filter(func.lower(User.email) == sender.lower()).first()
        if user is not None:
            return user
    return case.user


def _log_inbound(parsed, case_id, error=None):
    db.session.add(EmailLog(
        recipient=parsed['sender'] or 'unknown',
        sender=parsed['sender'] or None,
        subject=parsed['subject'][:300],
        body=parsed['body'] or '[no text body]',
        case_id=case_id,
        direction='inbound',
        status='received',
        message_id=parsed['message_id'],
        error=error))
    db.session.commit()


def process_message(raw):
    """Process one raw message; return a short status dict for the poller."""
    parsed = parse_inbound_message(raw)
    if EmailLog.query.filter_by(message_id=parsed['message_id']).first():
        return {'status': 'duplicate', 'message_id': parsed['message_id']}

    case = resolve_case(parsed)
    if case is None:
        review = InboundReview.query.filter_by(
            message_id=parsed['message_id']).first()
        if review is None:
            review = InboundReview(
                message_id=parsed['message_id'], sender=parsed['sender'],
                subject=parsed['subject'][:300], body=parsed['body'] or '',
                status='pending')
            db.session.add(review)
            db.session.commit()
        _log_inbound(parsed, None, 'No case matched subject, thread or reply token')
        return {'status': 'unrouted', 'message_id': parsed['message_id'],
                'review_id': review.id}
    if not _sender_is_authorized(case, parsed['sender']):
        _log_inbound(parsed, None,
                     f'Sender not authorized for case #{case.id}')
        return {'status': 'unauthorized', 'case_id': case.id,
                'message_id': parsed['message_id']}
    if not parsed['body']:
        _log_inbound(parsed, case.id, 'No readable text body')
        return {'status': 'empty', 'case_id': case.id,
                'message_id': parsed['message_id']}

    author = _comment_author(case, parsed['sender'])
    comment = Comment(content=parsed['body'], user_id=author.id,
                      case_id=case.id, is_internal=False, is_system=False)
    db.session.add(comment)
    db.session.flush()

    saved, skipped = [], []
    for filename, payload in parsed['attachments'][:MAX_ATTACHMENTS]:
        try:
            attachment = save_attachment_payload(
                case.id, filename, payload, uploader_id=author.id)
        except ValueError as exc:
            skipped.append(f'{filename}: {exc}')
            continue
        db.session.add(attachment)
        saved.append(attachment.filename)

    _log_inbound(parsed, case.id,
                 ', '.join(skipped) if skipped else None)
    log_audit('case_inbound_email', target_type='Case', target_id=case.id,
              user=author,
              details=(f'message_id={parsed["message_id"]} '
                       f'from={parsed["sender"] or "unknown"} '
                       f'comment_id={comment.id} '
                       f'attachments={len(saved)}'))
    return {'status': 'created', 'case_id': case.id,
            'comment_id': comment.id, 'attachments': saved,
            'message_id': parsed['message_id']}


def _imap_config():
    host = os.environ.get('IMAP_HOST', '').strip()
    username = os.environ.get('IMAP_USERNAME', '').strip()
    password = os.environ.get('IMAP_PASSWORD', '')
    if not host or not username or not password:
        raise RuntimeError(
            'IMAP_HOST, IMAP_USERNAME and IMAP_PASSWORD are required when '
            'INBOUND_MAIL_ENABLED=1')
    return {
        'host': host,
        'port': _env_int('IMAP_PORT', 993),
        'username': username,
        'password': password,
        'use_ssl': _env_flag('IMAP_USE_SSL', True),
        'mailbox': os.environ.get('IMAP_MAILBOX', 'INBOX').strip() or 'INBOX',
        'query': os.environ.get('INBOUND_MAIL_QUERY', 'UNSEEN'),
        'timeout': _env_int('IMAP_TIMEOUT_S', 30),
    }


def poll_once():
    """Poll the configured mailbox once, leaving failed messages unseen."""
    if not is_enabled():
        raise RuntimeError('Inbound mail is disabled (INBOUND_MAIL_ENABLED)')
    config = _imap_config()
    klass = imaplib.IMAP4_SSL if config['use_ssl'] else imaplib.IMAP4
    client = klass(config['host'], config['port'], timeout=config['timeout'])
    try:
        client.login(config['username'], config['password'])
        client.select(config['mailbox'])
        status, data = client.search(None, config['query'])
        if status != 'OK':
            raise RuntimeError(f'IMAP search failed: {data!r}')
        for number in (data[0] or b'').split():
            status, fetched = client.fetch(number, '(BODY.PEEK[])')
            if status != 'OK':
                logger.error('IMAP fetch failed for %s: %r', number, fetched)
                continue
            raw = next((item[1] for item in fetched
                        if isinstance(item, tuple) and len(item) > 1), None)
            try:
                result = process_message(raw)
            except Exception:
                logger.exception('Could not process inbound message %s', number)
                continue
            logger.info('Inbound message %s: %s', number, result)
            if result['status'] in ('created', 'duplicate', 'empty',
                                    'unauthorized'):
                client.store(number, '+FLAGS', '(\\Seen)')
    finally:
        try:
            client.close()
        finally:
            client.logout()


def run_poller(app):
    """Long-running loop used by ``inbound_mail_worker.py``."""
    while True:
        with app.app_context():
            try:
                poll_once()
            except Exception:
                logger.exception('Inbound mail poll failed')
            finally:
                db.session.remove()
        time.sleep(poll_interval())
