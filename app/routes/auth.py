import hashlib
import os
import secrets
from datetime import datetime

from flask import Blueprint, render_template, redirect, url_for, flash, request, session
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app import db, limiter, login_manager, auth_security
from app.audit import log_audit
from app.auth_tokens import TooManyTokens, consume_token, hash_token, issue_token
from app.email import send_email, send_email_result
from app.models import ApiToken, AuthToken, User
from app.forms import (LoginForm, RegisterForm, ChangePasswordForm,
                       ForgotPasswordForm, ResetPasswordForm, LoginMfaForm,
                       TwoFactorEnableForm, TwoFactorDisableForm)

auth_bp = Blueprint('auth', __name__)


def _start_session(user):
    """Log in and stamp the credential version into the session (H9)."""
    login_user(user)
    session['auth_version'] = user.auth_version
    session.modified = True


def _clear_recovery_codes(user):
    """H10: discard backup codes when 2FA is disabled or regenerated."""
    from app.models import RecoveryCode
    RecoveryCode.query.filter_by(user_id=user.id).delete()


@login_manager.user_loader
def load_user(user_id):
    # M13: a disabled account's existing session/cookie must stop working
    # immediately, not just at the next password login.
    user = User.query.get(int(user_id))
    if user is None or not user.is_active:
        return None
    # H9: sessions captured before a password reset are rejected. Sessions
    # without a version key (legacy/test clients) remain valid for compatibility.
    expected = session.get('auth_version')
    if expected is not None and expected != user.auth_version:
        return None
    return user


@auth_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit('10 per minute')
def login():
    if current_user.is_authenticated:
        return redirect(url_for('cases.dashboard'))
    # S4: slow down brute force before we even validate credentials.
    ip = request.remote_addr or 'unknown'
    if auth_security.ip_in_hard_cap(ip):
        auth_security.record_login_attempt(None, ip, success=False)
        flash('Too many failed attempts. Please try again later.', 'warning')
        return render_template('login.html', form=LoginForm(), captcha_challenge=None)
    auth_security.apply_login_delay(ip)

    # S4 follow-up: once an IP accrues enough failures, require a CAPTCHA.
    challenge = None
    if auth_security.captcha_required_for_ip(ip):
        challenge = auth_security.ensure_captcha_challenge()

    form = LoginForm()
    if form.validate_on_submit():
        username = form.username.data
        if challenge is not None:
            provided = request.form.get('captcha', '').strip()
            if not auth_security.captcha_matches(provided):
                auth_security.record_login_attempt(username, ip, success=False)
                flash('Security check failed. Please try again.', 'error')
                challenge = auth_security.regenerate_captcha_challenge()
                return render_template('login.html', form=form, captcha_challenge=challenge)
        user = User.query.filter_by(username=username).first()
        if user and not user.is_active:
            # M13: offboarded accounts never reach login_user() or the MFA step.
            auth_security.record_login_attempt(username, ip, success=False)
            flash('This account has been disabled. Contact an administrator.', 'error')
            return render_template('login.html', form=LoginForm(), captcha_challenge=challenge)
        if user and user.check_password(form.password.data):
            auth_security.record_login_attempt(username, ip, success=True)
            auth_security.clear_captcha_for_session()
            # F10: users with TOTP enabled must supply a second factor before the
            # session is established. We stash the verified user id (not a token)
            # and bounce to the code entry step rather than logging in yet.
            if user.totp_secret:
                session['mfa_user_id'] = user.id
                session['mfa_started_at'] = datetime.utcnow().isoformat()
                session['mfa_attempts'] = 0
                session.modified = True
                return redirect(url_for('auth.login_mfa'))
            _start_session(user)
            return redirect(url_for('cases.dashboard'))
        auth_security.record_login_attempt(username, ip, success=False)
        flash('Invalid username or password')
    return render_template('login.html', form=form, captcha_challenge=challenge)


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
@limiter.limit('5 per minute')
def forgot_password():
    """H9: email a single-use reset link without revealing account existence."""
    if current_user.is_authenticated:
        return redirect(url_for('cases.dashboard'))
    form = ForgotPasswordForm()
    if form.validate_on_submit():
        user = User.query.filter(
            func.lower(User.email) == form.email.data.strip().lower()).first()
        if user is not None and user.is_active:
            try:
                raw = issue_token(user, 'password_reset')
            except TooManyTokens:
                pass  # do not disclose whether the address exists
            else:
                link = url_for('auth.reset_password', token=raw, _external=True)
                send_email(
                    user.email, 'Reset your Case-Tool password',
                    f'Use this link within 30 minutes to reset your password:\n\n{link}\n\n'
                    'If you did not request this, ignore this message.\n',
                    log_body=False)
        flash('If that address has an account, a reset link has been sent.')
        return redirect(url_for('auth.login'))
    return render_template('forgot_password.html', form=form)


@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
@limiter.limit('10 per minute')
def reset_password(token):
    if current_user.is_authenticated:
        logout_user()
    # A GET must not consume the token; a POST validates and consumes it once.
    user = None
    row = AuthToken.query.filter_by(token_hash=hash_token(token),
                                    purpose='password_reset').first()
    if row is not None and row.used_at is None:
        user = row.user
    if (row is None or user is None or not user.is_active
            or row.expires_at <= datetime.utcnow()):
        flash('This reset link is invalid or has expired.')
        return redirect(url_for('auth.forgot_password'))

    form = ResetPasswordForm()
    if form.validate_on_submit():
        consumed = consume_token(token, 'password_reset')
        if consumed is None:
            flash('This reset link was already used or has expired.')
            return redirect(url_for('auth.forgot_password'))
        user = consumed.user
        if not user.is_active:
            flash('This reset link is invalid or has expired.')
            return redirect(url_for('auth.forgot_password'))
        user.set_password(form.new_password.data)
        user.force_password_reset = False
        user.auth_version += 1
        AuthToken.query.filter(
            AuthToken.user_id == user.id,
            AuthToken.used_at.is_(None)).update(
                {'used_at': datetime.utcnow()}, synchronize_session=False)
        db.session.commit()
        session.clear()  # drop any session captured before the reset
        flash('Password reset. Please login with your new password.')
        return redirect(url_for('auth.login'))
    return render_template('reset_password.html', form=form, token=token)


def _register_email_key():
    """M8: add a per-email throttle on top of the per-IP register limit."""
    from flask_limiter.util import get_remote_address
    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        if email:
            return f'register-email:{email}'
    return f'register-ip:{get_remote_address()}'


@auth_bp.route('/register', methods=['GET', 'POST'])
@limiter.limit('10 per minute')
@limiter.limit('5 per hour', key_func=_register_email_key)
def register():
    # S8: self-registration is opt-out. Admins can close registration (e.g. for
    # admin-approved onboarding) by setting ALLOW_SELF_REGISTRATION=false.
    allow_register = os.environ.get('ALLOW_SELF_REGISTRATION', 'true').lower() not in (
        '0', 'false', 'no', 'off'
    )
    if not allow_register:
        flash('Self-registration is currently disabled. Contact your administrator.')
        return redirect(url_for('auth.login'))
    if current_user.is_authenticated:
        return redirect(url_for('cases.dashboard'))
    form = RegisterForm()
    if form.validate_on_submit():
        # M19: email addresses are unique case-insensitively so a lookalike
        # address cannot squat another user's recovery/notification target.
        existing = User.query.filter(
            (User.username == form.username.data)
            | (func.lower(User.email) == form.email.data.lower())
        ).first()
        if existing:
            flash('Username or email already exists')
            return render_template('register.html', form=form)
        user = User(
            username=form.username.data,
            email=form.email.data,
            email_verified_at=None,  # M19: prove control of the address
        )
        user.set_password(form.password.data)
        try:
            db.session.add(user)
            db.session.commit()
            raw = issue_token(user, 'email_verification', ttl_minutes=1440)
            link = url_for('auth.verify_email', token=raw, _external=True)
            delivered, status = send_email_result(
                user.email, 'Verify your Case-Tool email address',
                f'Confirm this address within 24 hours:\n\n{link}\n',
                log_body=False)
            if status == 'sent':
                flash('Registration successful. Check your email to verify your '
                      'address, then login.')
            else:
                flash('Registration successful, but the verification email could '
                      'not be sent (delivery status: '
                      f'{status}). Contact an administrator to activate your '
                      'account.', 'warning')
            return redirect(url_for('auth.login'))
        except IntegrityError:
            db.session.rollback()
            flash('Username or email already exists')
    return render_template('register.html', form=form)


@auth_bp.route('/verify-email/<token>')
def verify_email(token):
    """M19: confirm control of a self-registered email address."""
    consumed = consume_token(token, 'email_verification')
    if consumed is None:
        flash('This verification link is invalid or has expired.')
        return redirect(url_for('auth.login'))
    user = consumed.user
    user.email_verified_at = datetime.utcnow()
    db.session.commit()
    flash('Email address verified. You can now submit cases.')
    return redirect(url_for('cases.dashboard') if current_user.is_authenticated
                    else url_for('auth.login'))


@auth_bp.route('/resend-verification', methods=['POST'])
@login_required
@limiter.limit('3 per minute')
def resend_verification():
    """M19: resend a verification link for an unverified account."""
    if current_user.email_verified_at:
        flash('This email address is already verified.')
        return redirect(url_for('cases.dashboard'))
    try:
        raw = issue_token(current_user, 'email_verification', ttl_minutes=1440)
    except TooManyTokens:
        flash('Too many verification emails requested. Try again later.')
        return redirect(url_for('cases.dashboard'))
    link = url_for('auth.verify_email', token=raw, _external=True)
    delivered, status = send_email_result(
        current_user.email, 'Verify your Case-Tool email address',
        f'Confirm this address within 24 hours:\n\n{link}\n',
        log_body=False)
    if status == 'sent':
        flash('A new verification link has been sent.')
    else:
        flash('The verification email could not be sent '
              f'(delivery status: {status}). Contact an administrator.',
              'warning')
    return redirect(url_for('cases.dashboard'))


@auth_bp.route('/change_password', methods=['GET', 'POST'])
@login_required
def change_password():
    form = ChangePasswordForm()
    if form.validate_on_submit():
        if not current_user.check_password(form.current_password.data):
            flash('Current password is incorrect')
            return render_template('change_password.html', form=form)
        current_user.set_password(form.new_password.data)
        # H9: a password change invalidates other sessions too.
        current_user.auth_version += 1
        session['auth_version'] = current_user.auth_version
        # F3: clearing an admin-forced reset lets the user proceed normally.
        current_user.force_password_reset = False
        db.session.commit()
        flash('Password changed successfully')
        return redirect(url_for('cases.dashboard'))
    return render_template('change_password.html', form=form)


@auth_bp.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('auth.login'))


MFA_SESSION_TTL_SECONDS = 300
MFA_MAX_ATTEMPTS = 5


def _clear_mfa_session():
    for key in ('mfa_user_id', 'mfa_started_at', 'mfa_attempts'):
        session.pop(key, None)
    session.modified = True


@auth_bp.route('/login/two-factor', methods=['GET', 'POST'])
@limiter.limit('10 per minute')
def login_mfa():
    """F10/M20: second-factor entry with an expiring, rate-limited challenge."""
    if current_user.is_authenticated:
        return redirect(url_for('cases.dashboard'))
    user_id = session.get('mfa_user_id')
    if not user_id:
        # No pending verification (e.g. direct navigation) -> start over.
        return redirect(url_for('auth.login'))
    started_at = session.get('mfa_started_at')
    if not started_at:
        # Sessions created before M20 still have a pending MFA user; give them
        # a fresh window instead of locking out an in-flight login.
        session['mfa_started_at'] = datetime.utcnow().isoformat()
        session.modified = True
        expired = False
    else:
        try:
            started = datetime.fromisoformat(started_at)
            expired = (datetime.utcnow() - started).total_seconds() > MFA_SESSION_TTL_SECONDS
        except (TypeError, ValueError):
            expired = True
    if expired or session.get('mfa_attempts', 0) >= MFA_MAX_ATTEMPTS:
        _clear_mfa_session()
        flash('Two-factor verification expired. Please login again.', 'error')
        return redirect(url_for('auth.login'))

    form = LoginMfaForm()
    if form.validate_on_submit():
        user = User.query.get(user_id)
        if user is not None and not user.is_active:
            # M13: an account disabled between password and code entry cannot
            # complete the second factor.
            _clear_mfa_session()
            flash('This account has been disabled. Contact an administrator.', 'error')
            return redirect(url_for('auth.login'))
        from app.totp import matching_step
        from app.recovery_codes import consume_code
        step = matching_step(user.totp_secret, form.code.data) if user else None
        # M20: a step already used for a successful login cannot be replayed.
        verified_totp = False
        if step is not None and (user.totp_last_step is None
                                 or step > user.totp_last_step):
            verified_totp = _record_totp_step(user, step)
        if user and (verified_totp or consume_code(user, form.code.data)):
            _clear_mfa_session()
            _start_session(user)
            return redirect(url_for('cases.dashboard'))
        session['mfa_attempts'] = session.get('mfa_attempts', 0) + 1
        session.modified = True
        if session['mfa_attempts'] >= MFA_MAX_ATTEMPTS:
            _clear_mfa_session()
            flash('Too many failed verification attempts. Please login again.',
                  'error')
            return redirect(url_for('auth.login'))
        flash('Invalid verification code', 'error')
    return render_template('login_two_factor.html', form=form)


def _record_totp_step(user, step):
    """Persist the highest consumed TOTP counter; commit before granting access."""
    user.totp_last_step = step
    try:
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


@auth_bp.route('/settings/notifications', methods=['GET', 'POST'])
@login_required
def notification_settings():
    """M3: self-service in-app/email channel and event-type preferences."""
    from app.notifications import EVENT_LABELS
    if request.method == 'POST':
        current_user.notify_in_app = bool(request.form.get('notify_in_app'))
        current_user.notify_email = bool(request.form.get('notify_email'))
        selected = [e for e in request.form.getlist('notify_events')
                    if e in EVENT_LABELS]
        # An empty selection means "all event types" (NULL in the DB).
        current_user.notify_events = ','.join(selected) if selected else None
        db.session.commit()
        flash('Notification preferences saved')
        return redirect(url_for('auth.notification_settings'))
    selected = [e.strip() for e in (current_user.notify_events or '').split(',')
                if e.strip()]
    return render_template('notification_preferences.html',
                           event_labels=EVENT_LABELS, selected=selected)


@auth_bp.route('/settings/two-factor', methods=['GET', 'POST'])
@login_required
def two_factor_settings():
    """F10/H10: self-service enable/disable of TOTP two-factor authentication."""
    if current_user.totp_secret:
        from app.recovery_codes import remaining_count
        form = TwoFactorDisableForm()
        if form.validate_on_submit():
            if not current_user.check_password(form.current_password.data):
                form.current_password.errors = ['Current password is incorrect']
                return render_template('two_factor.html', enabled=True, form=form)
            current_user.totp_secret = None
            current_user.totp_last_step = None
            _clear_recovery_codes(current_user)
            db.session.commit()
            session.pop('mfa_pending_secret', None)
            flash('Two-factor authentication disabled')
            return redirect(url_for('auth.two_factor_settings'))
        return render_template('two_factor.html', enabled=True, form=form,
                               remaining_codes=remaining_count(current_user))

    # Disabled: mint a pending secret (shown to the user) unless one exists.
    if not session.get('mfa_pending_secret'):
        from app.totp import generate_secret
        session['mfa_pending_secret'] = generate_secret()
        session.modified = True
    form = TwoFactorEnableForm()
    if form.validate_on_submit():
        from app.totp import verify_totp
        secret = session.get('mfa_pending_secret')
        if secret and verify_totp(secret, form.code.data):
            from app.recovery_codes import generate_codes
            current_user.totp_secret = secret
            current_user.totp_last_step = None
            codes = generate_codes(current_user)
            session.pop('mfa_pending_secret', None)
            return render_template('two_factor_recovery_codes.html', codes=codes)
        form.code.errors = ['Invalid code. Re-enter the code from your authenticator app.']
    from app.totp import provisioning_uri
    uri = provisioning_uri(session['mfa_pending_secret'], current_user.email)
    # L1: render the provisioning URI as a QR so users can scan it instead of
    # transcribing a base32 key. Generated in-memory; never cached or logged.
    qr_data_uri = None
    try:
        import base64
        import io

        import qrcode

        image = qrcode.make(uri)
        buffer = io.BytesIO()
        image.save(buffer, format='PNG')
        qr_data_uri = ('data:image/png;base64,' +
                       base64.b64encode(buffer.getvalue()).decode('ascii'))
    except ImportError:  # keep manual setup usable if the optional lib is absent
        pass
    return render_template(
        'two_factor.html',
        enabled=False,
        form=form,
        secret=session.get('mfa_pending_secret'),
        uri=uri,
        qr_data_uri=qr_data_uri,
    )


@auth_bp.route('/settings/two-factor/recovery-codes', methods=['POST'])
@login_required
def regenerate_recovery_codes():
    """H10: issue a fresh set of backup codes after proving account ownership."""
    if not current_user.totp_secret:
        return redirect(url_for('auth.two_factor_settings'))
    form = TwoFactorDisableForm()
    if form.validate_on_submit() and current_user.check_password(
            form.current_password.data):
        from app.recovery_codes import generate_codes
        codes = generate_codes(current_user)
        return render_template('two_factor_recovery_codes.html', codes=codes)
    flash('Current password is incorrect')
    return redirect(url_for('auth.two_factor_settings'))


@auth_bp.route('/settings/appearance', methods=['GET', 'POST'])
@login_required
def appearance_settings():
    """Theme and personal display timezone preferences."""
    if request.method == 'POST':
        theme = (request.form.get('theme') or 'dark').strip()
        if theme not in ('dark', 'light', 'high_contrast'):
            flash('Select a valid theme', 'error')
            return redirect(url_for('auth.appearance_settings'))
        tz_name = (request.form.get('timezone') or '').strip()
        if tz_name:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
            try:
                ZoneInfo(tz_name)
            except (ZoneInfoNotFoundError, ValueError, TypeError):
                flash('Unknown timezone (use an IANA name such as Europe/London).',
                      'error')
                return redirect(url_for('auth.appearance_settings'))
        current_user.theme = theme
        current_user.timezone = tz_name or None
        db.session.commit()
        flash('Appearance settings saved')
        return redirect(url_for('auth.appearance_settings'))
    return render_template('appearance_settings.html')


@auth_bp.route('/settings/api-tokens', methods=['GET', 'POST'])
@login_required
def api_tokens():
    """Create and revoke bearer tokens for the automation API."""
    new_token = None
    if request.method == 'POST':
        name = (request.form.get('name') or 'API token').strip()[:100] or 'API token'
        raw = 'cms_' + secrets.token_urlsafe(32)
        token = ApiToken(
            user_id=current_user.id, name=name,
            token_hash=hashlib.sha256(raw.encode()).hexdigest(),
            prefix=raw[:12])
        db.session.add(token)
        db.session.commit()
        log_audit('api_token_create', target_type='ApiToken', target_id=token.id,
                  details=f'name="{name}" prefix={token.prefix}')
        new_token = raw
        flash('API token created. Copy it now; it will not be shown again.')
    tokens = (ApiToken.query.filter_by(user_id=current_user.id)
              .order_by(ApiToken.created_at.desc()).all())
    return render_template('api_tokens.html', tokens=tokens,
                           new_token=new_token)


@auth_bp.route('/settings/api-tokens/<int:token_id>/revoke', methods=['POST'])
@login_required
def revoke_api_token(token_id):
    token = ApiToken.query.filter_by(id=token_id,
                                     user_id=current_user.id).first_or_404()
    if token.revoked_at is None:
        token.revoked_at = datetime.utcnow()
        db.session.commit()
        log_audit('api_token_revoke', target_type='ApiToken', target_id=token.id,
                  details=f'prefix={token.prefix}')
        flash('API token revoked')
    return redirect(url_for('auth.api_tokens'))
