"""H9/M19: short-lived, single-use auth tokens.

Only SHA-256 digests are persisted; the raw secret exists in the emailed link
(and in the reset form action) only. Tokens are scoped by *purpose* so a reset
link cannot be used to verify an email address, and vice versa.
"""
import hashlib
import os
import secrets
from datetime import datetime, timedelta

from app import db
from app.models import AuthToken


class TooManyTokens(Exception):
    """Raised when a user requests more tokens than the configured rate allows."""


def hash_token(raw):
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def issue_token(user, purpose, ttl_minutes=None, max_recent=3, window_minutes=60):
    """Issue a fresh token, invalidating any outstanding ones for this purpose.

    Returns the raw token (never stored). ``max_recent`` bounds how many tokens
    may be requested in a window so the endpoint cannot be used as a mail bomb.
    """
    if ttl_minutes is None:
        ttl_minutes = int(os.environ.get('AUTH_TOKEN_TTL_MIN', '30'))
    now = datetime.utcnow()
    cutoff = now - timedelta(minutes=window_minutes)
    recent = AuthToken.query.filter(
        AuthToken.user_id == user.id,
        AuthToken.purpose == purpose,
        AuthToken.created_at >= cutoff,
    ).count()
    if recent >= max_recent:
        raise TooManyTokens()

    outstanding = AuthToken.query.filter_by(
        user_id=user.id, purpose=purpose, used_at=None).all()
    for token in outstanding:
        token.used_at = now

    raw = secrets.token_urlsafe(32)
    db.session.add(AuthToken(
        user_id=user.id, purpose=purpose, token_hash=hash_token(raw),
        created_at=now, expires_at=now + timedelta(minutes=ttl_minutes)))
    db.session.commit()
    return raw


def consume_token(raw, purpose):
    """Return a live token row and mark it used, or None if invalid/expired."""
    if not raw:
        return None
    token = AuthToken.query.filter_by(token_hash=hash_token(raw), purpose=purpose).first()
    now = datetime.utcnow()
    if token is None or token.used_at is not None or token.expires_at <= now:
        return None
    token.used_at = now
    db.session.commit()
    return token


def pending_token(user, purpose):
    """Return a live token row without consuming it (used to validate a form GET)."""
    if user is None:
        return None
    token = AuthToken.query.filter_by(
        user_id=user.id, purpose=purpose, used_at=None).first()
    if token is None or token.expires_at <= datetime.utcnow():
        return None
    return token
