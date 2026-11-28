"""S6 — Optional encryption of sensitive OrgSetting values (e.g. SMTP password)
at rest in the database.

Design:
  * Uses Fernet (symmetric, authenticated encryption).
  * Key comes from the ``SMTP_ENCRYPTION_KEY`` environment variable (a base64
    urlsafe-512 Fernet key, e.g. produced by ``fernet.generate_key()``).
  * Fail-open + loud: if no key is configured, values are stored/returned as
    plaintext and a one-time warning is logged. This keeps existing deployments
    working while making the insecure posture visible.
  * Legacy-tolerant decryption: values that were never encrypted (or were
    encrypted under a different key) are returned unchanged rather than raising,
    so a rotated/missing key degrades gracefully instead of breaking mail.

Because encryption is opt-in via env, operators who want S6 actually enforced
should set SMTP_ENCRYPTION_KEY and treat an unset key as a config error in their
deploy manifest.
"""
import os
import warnings

from cryptography.fernet import Fernet

_warned = False


def _key():
    raw = os.environ.get('SMTP_ENCRYPTION_KEY')
    if not raw:
        return None
    # Fernet keys are base64 urlsafe 44-char strings; encode for Fernet.
    return raw.encode()


def _warn_once(message):
    global _warned
    if not _warned:
        _warned = True
        warnings.warn(message, stacklevel=2)
        try:
            from flask import current_app
            current_app.logger.warning(message)
        except Exception:
            print(f"[security] {message}")


def _required():
    """L6: deployments may require encryption instead of the legacy fallback."""
    return os.environ.get('SMTP_ENCRYPTION_REQUIRED', '').strip().lower() in (
        '1', 'true', 'yes', 'on')


def encrypt_plaintext(plaintext):
    """Encrypt ``plaintext``; return unchanged (with warning) if no key set.

    With ``SMTP_ENCRYPTION_REQUIRED=1`` an absent key is a hard configuration
    error instead of a silent plaintext write.
    """
    if not plaintext:
        return plaintext
    key = _key()
    if not key:
        if _required():
            raise RuntimeError(
                'SMTP_ENCRYPTION_REQUIRED is set but SMTP_ENCRYPTION_KEY is missing.')
        _warn_once('SMTP_ENCRYPTION_KEY not set — sensitive values stored in plaintext.')
        return plaintext
    return Fernet(key).encrypt(plaintext.encode()).decode()


def decrypt_or_plain(token):
    """Decrypt a stored token; fall back to the raw value if undecryptable
    (legacy plaintext, missing key, or rotated key).

    L6: key-rotation failures are no longer silent — they are logged loudly,
    and ``SMTP_ENCRYPTION_REQUIRED=1`` turns them into a hard error so the
    operator must re-enter the credential under the current key.
    """
    if not token:
        return token
    key = _key()
    if not key:
        if _required():
            raise RuntimeError(
                'SMTP_ENCRYPTION_REQUIRED is set but SMTP_ENCRYPTION_KEY is missing.')
        return token
    try:
        return Fernet(key).decrypt(token.encode()).decode()
    except Exception as exc:
        message = ('Cannot decrypt stored SMTP credential with the current '
                   f'SMTP_ENCRYPTION_KEY ({type(exc).__name__}); legacy plaintext '
                   'or a rotated key. Re-enter the password in Organization Settings.')
        _warn_once(message)
        if _required():
            raise RuntimeError(message) from exc
        # Legacy deployments still work, but the degradation is now visible.
        return token
