"""Per-case reply tokens for safe inbound email threading."""
import re
import secrets

from app import db

TOKEN_RE = re.compile(r'reply\+([A-Za-z0-9_-]+)@', re.IGNORECASE)


def ensure_reply_token(case):
    if not case.reply_token:
        case.reply_token = secrets.token_urlsafe(24)
    return case.reply_token


def reply_address(case, from_email):
    token = ensure_reply_token(case)
    domain = 'localhost'
    if from_email and '@' in from_email:
        domain = from_email.rsplit('@', 1)[1].strip() or 'localhost'
    return f'reply+{token}@{domain}'


def token_from_recipients(recipients):
    for value in recipients or []:
        match = TOKEN_RE.search(value or '')
        if match:
            return match.group(1)
    return None
