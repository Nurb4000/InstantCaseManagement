"""H10: single-use backup codes for users who lose their authenticator device.

Only SHA-256 digests of the normalized codes are stored. Codes are shown to the
user once, at enable/regeneration time, and can be entered in place of a TOTP
code on the second-factor login step.
"""
import hashlib
import secrets

from app import db
from app.models import RecoveryCode

CODE_COUNT = 10


def normalize(code):
    return ''.join(ch for ch in (code or '').upper() if ch.isalnum())


def hash_code(code):
    return hashlib.sha256(normalize(code).encode('utf-8')).hexdigest()


def generate_codes(user, count=CODE_COUNT):
    """Replace all existing codes and return the new plaintext values once."""
    RecoveryCode.query.filter_by(user_id=user.id).delete()
    plain = [secrets.token_hex(5).upper() for _ in range(count)]
    from datetime import datetime
    for value in plain:
        db.session.add(RecoveryCode(user_id=user.id,
                                    code_hash=hash_code(value),
                                    created_at=datetime.utcnow()))
    db.session.commit()
    return plain


def consume_code(user, code):
    """Redeem one unused code. Returns True on success, False otherwise."""
    if not user or not code:
        return False
    row = RecoveryCode.query.filter_by(user_id=user.id,
                                       code_hash=hash_code(code),
                                       used_at=None).first()
    if row is None:
        return False
    from datetime import datetime
    row.used_at = datetime.utcnow()
    db.session.commit()
    return True


def remaining_count(user):
    if user is None:
        return 0
    return RecoveryCode.query.filter_by(user_id=user.id, used_at=None).count()
