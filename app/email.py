import logging
import os
import smtplib
import ssl
import uuid
from datetime import datetime
from email.mime.text import MIMEText

from app import crypto, db
from app.models import EmailLog, EmailTemplate, OrgSetting
from app.notifications import create_notification, wants_email

logger = logging.getLogger(__name__)


def _env_flag(name, default=True):
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def _env_int(name, default, minimum=1, maximum=300):
    try:
        return max(minimum, min(maximum, int(os.environ.get(name, default))))
    except (TypeError, ValueError):
        return default


def _get_smtp_config():
    org = OrgSetting.get()
    return {
        'server': org.smtp_server or 'localhost',
        'port': org.smtp_port or 587,
        'username': org.smtp_username or '',
        # S6: decrypt at rest; falls back to plaintext for legacy/unset keys.
        'password': crypto.decrypt_or_plain(org.smtp_password or ''),
        'from_email': org.smtp_from_email or 'noreply@example.com',
        'use_tls': org.smtp_use_tls if org.smtp_use_tls is not None else True,
    }


def _log_result(to, subject, stored_body, case_id, status, error=None,
                message_id=None):
    db.session.add(EmailLog(
        recipient=to, subject=subject, body=stored_body, case_id=case_id,
        direction='outgoing', status=status, error=error,
        message_id=message_id))
    db.session.commit()


def send_email_result(to, subject, body, case_id=None, log_body=True,
                      attachments=None):
    """Deliver an email and return ``(delivered, status)``.

    M18: delivery state is explicit — ``sent``, ``logged`` (no SMTP configured),
    ``disabled`` or ``failed`` — so callers can give honest feedback.
    ``log_body=False`` keeps security-token links out of the outbox.
    """
    stored_body = body if log_body else '[redacted: security token email]'
    message_id = f'<{uuid.uuid4().hex}@instantcasemanagement.local>'
    if not _env_flag('EMAIL_ENABLED', True):
        _log_result(to, subject, stored_body, case_id, 'disabled',
                    message_id=message_id)
        return False, 'disabled'

    try:
        config = _get_smtp_config()
    except RuntimeError as exc:
        logger.error('SMTP credential configuration error: %s', exc)
        _log_result(to, subject, stored_body, case_id, 'failed',
                    'credential configuration error', message_id=message_id)
        return False, 'failed'
    if not config['server'] or config['server'] == 'localhost':
        _log_result(to, subject, stored_body, case_id, 'logged',
                    message_id=message_id)
        logger.info('SMTP is not configured; email to %s was logged only', to)
        return True, 'logged'

    if attachments:
        from email import encoders
        from email.mime.base import MIMEBase
        from email.mime.multipart import MIMEMultipart
        msg = MIMEMultipart()
        msg.attach(MIMEText(body))
        for filename, content, mimetype in attachments:
            maintype, subtype = (mimetype or 'application/octet-stream').split('/', 1)
            part = MIMEBase(maintype, subtype)
            part.set_payload(content)
            encoders.encode_base64(part)
            part.add_header('Content-Disposition', 'attachment',
                            filename=filename)
            msg.attach(part)
    else:
        msg = MIMEText(body)
    msg['Subject'] = subject
    msg['From'] = config['from_email']
    msg['To'] = to
    msg['Message-ID'] = message_id
    if case_id:
        try:
            from app.models import Case
            from app.reply_tokens import reply_address
            case = Case.query.get(case_id)
            if case is not None:
                msg['Reply-To'] = reply_address(case, config['from_email'])
                db.session.commit()
        except Exception:
            logger.exception('Could not add Reply-To for case %s', case_id)

    timeout = _env_int('SMTP_TIMEOUT_S', 10)
    retries = _env_int('SMTP_MAX_RETRIES', 1, 0, 5)
    last_error = None
    for attempt in range(retries + 1):
        try:
            with smtplib.SMTP(config['server'], config['port'],
                              timeout=timeout) as s:
                if config['use_tls']:
                    s.starttls(context=ssl.create_default_context())
                if config['username'] and config['password']:
                    s.login(config['username'], config['password'])
                s.send_message(msg)
            _log_result(to, subject, stored_body, case_id, 'sent',
                        message_id=message_id)
            return True, 'sent'
        except (smtplib.SMTPException, OSError) as exc:
            last_error = type(exc).__name__
            logger.warning('SMTP send attempt %s/%s failed: %s',
                           attempt + 1, retries + 1, last_error)
    _log_result(to, subject, stored_body, case_id, 'failed', last_error,
                message_id=message_id)
    return False, 'failed'


def send_email(to, subject, body, case_id=None, log_body=True):
    """Backward-compatible boolean wrapper around :func:`send_email_result`."""
    return send_email_result(to, subject, body, case_id=case_id,
                             log_body=log_body)[0]


def send_test_email(to):
    """M18: admin-triggered SMTP verification."""
    return send_email_result(
        to, 'Case-Tool SMTP test',
        'This message confirms your Case-Tool SMTP settings are working.')


def render_named_template(name, default_subject='', default_body='', **context):
    """M18: render an admin-editable template, falling back to built-in text."""
    try:
        return EmailTemplate.render(name, default_subject, default_body,
                                    **context)
    except Exception:
        logger.exception('Invalid email template %s; using default', name)
        return default_subject, default_body


def _case_summary(case):
    return (
        f'Case #{case.id}: {case.title}\n'
        f'Type: {case.case_type or "N/A"}\n'
        f'Category: {case.category or "N/A"}\n'
        f'Status: {case.status}\n'
        f'Description: {case.description[:200]}'
    )


def _notify_user(user, subject, body, case_id=None, event_type=None):
    """Send a notification email.

    Returns True when no email needed sending or it was sent successfully, and
    False when an attempted send failed (Q6: so callers can surface the error).
    """
    if wants_email(user, event_type) and user.email:
        return send_email(user.email, subject, body, case_id=case_id)
    return True


def notify_group_assignment(case, event_type='group_assigned'):
    if not case.assignment_group or not case.assignment_group.manager:
        return True
    mgr = case.assignment_group.manager
    subject = f'[Case #{case.id}] New case assigned to {case.assignment_group.name}'
    body = (
        f'A new case has been assigned to your group "{case.assignment_group.name}".\n\n'
        f'{_case_summary(case)}'
    )
    # M3: group/transfer events were previously email-only.
    create_notification(
        case, mgr, event_type,
        f'Case #{case.id} {event_type.replace("_", " ")}',
        f'"{case.title}" is now assigned to "{case.assignment_group.name}".')
    return _notify_user(mgr, subject, body, case_id=case.id,
                        event_type=event_type)


def notify_user_assignment(case, user):
    subject = f'[Case #{case.id}] Case assigned to you'
    body = (
        f'Case #{case.id} has been assigned to you.\n\n'
        f'{_case_summary(case)}'
    )
    sent = _notify_user(user, subject, body, case_id=case.id,
                        event_type='assigned')
    # F7: also surface an in-app notification so the assignee sees it on the
    # dashboard/nav even if email is disabled or bounces.
    _create_assignment_notification(case, user)
    return sent


def _create_assignment_notification(case, user):
    """F7: record an in-app "case assigned" notification for ``user``."""
    create_notification(
        case, user, 'assigned',
        f'Case #{case.id} assigned to you',
        f'"{case.title}" has been assigned to you.',
    )


def _create_breach_notification(case, event_type, title, details):
    """F7: notify the staff who can act when a case breaches its SLA/OLA target.

    Recipients: the assignee (if staff), else the assignment group's staff, else
    all admins. This is broader than the escalation email (which goes only to the
    assignee/manager) so unassigned breaching cases still reach willing staff.
    """
    from app.models import User
    if case.assigned_to and case.assigned_to.is_staff:
        recipients = [case.assigned_to]
    elif case.assignment_group:
        recipients = [u for u in case.assignment_group.users if u.is_staff]
    else:
        recipients = User.query.filter_by(is_staff=True, is_admin=True).all()
    for r in recipients:
        create_notification(case, r, event_type, title, details or '')


def notify_comment_added(comment, case, commenter):
    if case.assigned_to and commenter.id != case.assigned_to.id:
        recipient = case.assigned_to
    elif case.assignment_group and case.assignment_group.manager:
        recipient = case.assignment_group.manager
    else:
        recipient = None

    if not recipient or recipient.id == commenter.id:
        return True

    subject = f'[Case #{case.id}] New comment by {commenter.username}'
    body = (
        f'{commenter.username} added a comment to Case #{case.id}:\n\n'
        f'"{comment.content}"'
    )
    create_notification(
        case, recipient, 'comment',
        f'New comment on case #{case.id}',
        f'{commenter.username} commented on "{case.title}".')
    return _notify_user(recipient, subject, body, case_id=case.id,
                        event_type='comment')


def notify_resolution(case, reason, last_comment=None):
    if not case.user or not case.user.email:
        return True
    subject = f'[Case #{case.id}] Case resolved'
    body = (
        f'Case #{case.id} has been resolved.\n\n'
        f'{_case_summary(case)}\n'
    )
    if last_comment:
        body += f'\nLast comment:\n"{last_comment.content}"\n'
    body += f'\nResolution note: {reason}'
    create_notification(
        case, case.user, 'resolved',
        f'Case #{case.id} resolved',
        f'"{case.title}" has been resolved.')
    return _notify_user(case.user, subject, body, case_id=case.id,
                        event_type='resolved')


def notify_escalation(case, event_type, details, preference_event=None):
    if case.assigned_to:
        recipient = case.assigned_to
    elif case.assignment_group and case.assignment_group.manager:
        recipient = case.assignment_group.manager
    else:
        recipient = None

    if not recipient:
        return True

    label = event_type.replace('_', ' ').title()
    subject = f'[Case #{case.id}] {label}'
    body = (
        f'Case #{case.id} has triggered an escalation: {label}\n\n'
        f'{_case_summary(case)}\n\n'
        f'Details: {details or "N/A"}'
    )
    if preference_event is None:
        preference_event = ('sla_breach' if 'sla' in event_type.lower()
                            else 'ola_breach' if 'ola' in event_type.lower()
                            else None)
    return _notify_user(recipient, subject, body, case_id=case.id,
                        event_type=preference_event)
