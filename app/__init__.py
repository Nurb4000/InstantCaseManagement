import os
from flask import Flask
from sqlalchemy import event
from sqlalchemy.engine import Engine
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFProtect
from dotenv import load_dotenv

load_dotenv()

db = SQLAlchemy()
login_manager = LoginManager()
migrate = Migrate()
limiter = Limiter(key_func=get_remote_address)
csrf = CSRFProtect()


# Placeholder / well-known-weak values that must never sign sessions in production.
_WEAK_SECRETS = {
    '', 'secret', 'changeme', 'changeme123', 'dev', 'development', 'test',
    'random', 'your-secret-key', 'replace-me', 'generate-a-random-secret-key-here',
    'please-change-me', 'change-me',
    # H12: values shipped in .env.example must never be usable verbatim.
    'set-a-long-random-secret-key-here',
}

# Obvious instructional placeholders, e.g. "SET-...-HERE" / "CHANGE_ME_NOW".
_WEAK_SECRET_PATTERNS = ('set-a-', 'set_', 'change-me', 'changeme', 'replace-me',
                         'please-change', 'change-this', 'before-deploying',
                         'your-secret', 'here', 'example')


def _is_weak_secret(key):
    if not key or len(key) < 32:
        return True
    lowered = key.lower()
    if lowered in _WEAK_SECRETS:
        return True
    return any(token in lowered for token in _WEAK_SECRET_PATTERNS)


@event.listens_for(Engine, 'connect')
def _configure_sqlite_connection(dbapi_connection, connection_record):
    """M21: enable declared FK policies and tolerate concurrent writers.

    SQLite ignores foreign keys unless *every* connection opts in, so the
    listener is registered on the Engine class before any engine is created.
    WAL lets readers and the background scheduler coexist with web workers;
    it is skipped for in-memory/temporary databases where it is unsupported.
    """
    import sqlite3

    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.execute('PRAGMA busy_timeout=30000')
        try:
            cursor.execute('PRAGMA journal_mode=WAL')
        except sqlite3.DatabaseError:
            pass  # e.g. in-memory DB — no WAL to enable
    finally:
        cursor.close()


def _env_flag(name, default=True):
    """Read a boolean environment flag (H13)."""
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def _is_flask_db_command():
    """True when running under ``flask db ...`` (init/migrate/upgrade/...)."""
    import sys
    return 'db' in sys.argv[1:]


def _legacy_schema_drift(inspector):
    """H8: list tables/columns missing from a legacy DB before stamping head.

    Stamping a genuinely old schema as current would silently skip every later
    migration, so we only allow the shortcut when the live schema already
    contains everything the current models declare.
    """
    import app.models  # noqa: F401 — registers every model on db.metadata

    problems = []
    present = set(inspector.get_table_names())
    for table in db.metadata.sorted_tables:
        if table.name not in present:
            problems.append(f'table {table.name}')
            continue
        db_columns = {c['name'] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name not in db_columns:
                problems.append(f'{table.name}.{column.name}')
    return problems


def _initialize_database(app):
    """Q2/H8: apply schema via Flask-Migrate instead of hand-rolled ALTER TABLE.

    - Fresh DB: ``upgrade()`` runs the initial migration and builds every table.
    - Legacy DB (built by the old create_all/ALTER path, no alembic history):
      ``upgrade()`` hits "table already exists". We verify the live schema
      matches the models before stamping ``head``; otherwise startup fails with
      an explicit list of missing objects so nothing is silently skipped.
    """
    import sqlalchemy as sa
    from sqlalchemy.exc import OperationalError
    from flask_migrate import upgrade, stamp

    with app.app_context():
        inspector = sa.inspect(db.engine)
        has_version_table = 'alembic_version' in inspector.get_table_names()
        try:
            upgrade()
        except OperationalError as exc:
            if not has_version_table and 'exists' in str(exc).lower():
                drift = _legacy_schema_drift(inspector)
                if drift:
                    raise RuntimeError(
                        'Legacy database schema is missing objects that the '
                        'current migrations add: ' + ', '.join(drift) +
                        '. Apply the pending Flask-Migrate revisions manually '
                        'before starting the application.'
                    ) from exc
                stamp(revision='head')
            else:
                raise


def _seed_initial_data(app):
    from app.models import OrgSetting, CaseState, CaseType, CaseCategory, Group, User
    from app.forms import password_is_strong

    # Ensure OrgSetting exists
    if not OrgSetting.query.get(1):
        db.session.add(OrgSetting(id=1))
        db.session.commit()

    # H4: the third element marks states that pause the SLA clock.
    default_states = [
        ('New', 0, False),
        ('In Progress', 1, False),
        ('On Hold', 2, False),
        ('Waiting on Customer', 3, True),
        ('Waiting on Vendor', 4, True),
        ('Waiting on Resolution Approval', 5, True),
    ]
    for name, order, pauses_sla in default_states:
        # Migration f0a6d2c4e810 sets the default on existing rows; here we
        # only seed missing states, so an admin's later choice is preserved.
        if not CaseState.query.filter_by(name=name).first():
            db.session.add(CaseState(name=name, sort_order=order,
                                     pauses_sla=pauses_sla))

    default_types = ['Technical', 'Billing', 'Account', 'Feature Request', 'Other']
    for i, name in enumerate(default_types):
        if not CaseType.query.filter_by(name=name).first():
            db.session.add(CaseType(name=name, sort_order=i))

    default_categories = ['Hardware', 'Software', 'Network', 'Security', 'Performance', 'Other']
    for i, name in enumerate(default_categories):
        if not CaseCategory.query.filter_by(name=name).first():
            db.session.add(CaseCategory(name=name, sort_order=i))

    db.session.commit()

    if os.environ.get('ADMIN_CREATE', '').lower() in ('1', 'true', 'yes'):
        if not Group.query.filter_by(name='Triage').first():
            triage_group = Group(name='Triage', description='Initial case handling group')
            db.session.add(triage_group)
            db.session.commit()
        else:
            triage_group = Group.query.filter_by(name='Triage').first()

        if User.query.filter_by(username='admin').first():
            pass  # admin already exists; leave it alone
        elif password_is_strong(os.environ.get('ADMIN_PASSWORD', '')):
            # Operator supplied a strong password; create the admin with it.
            admin_user = User(
                username='admin', email='admin@example.com',
                is_staff=True, is_admin=True,
            )
            admin_user.set_password(os.environ.get('ADMIN_PASSWORD'))
            admin_user.groups.append(triage_group)
            db.session.add(admin_user)
            db.session.commit()
            app.logger.info("Admin account 'admin' created.")
        else:
            # S2: never bootstrap the admin with a weak/default password.
            # Refuse to create the account and fail loudly so the operator
            # knows to set a strong ADMIN_PASSWORD before first use.
            app.logger.error(
                "ADMIN_PASSWORD is missing or too weak (got %r). Refusing to "
                "create the admin account with a default password. Set a strong "
                "ADMIN_PASSWORD (>=12 chars, upper+lower+number+special, not a "
                "common password) in your environment and restart. Common "
                "passwords such as 'changeme123' are rejected.",
                os.environ.get('ADMIN_PASSWORD') or '(unset)',
            )


def _configure_logging(app):
    """M22: optional rotating request log file (stderr logging stays intact)."""
    log_file = os.environ.get('LOG_FILE')
    if not log_file:
        return
    import logging
    from logging.handlers import RotatingFileHandler

    handler = RotatingFileHandler(log_file, maxBytes=10 * 1024 * 1024,
                                  backupCount=5)
    handler.setFormatter(logging.Formatter(
        '%(asctime)s %(levelname)s [%(process)d] %(message)s'))
    app.logger.addHandler(handler)
    app.logger.setLevel(logging.INFO)


def create_app(testing=False):
    app = Flask(__name__, template_folder='../templates')
    # M20: only trust forwarded headers when an operator explicitly says a
    # reverse proxy is in front of the app. Otherwise X-Forwarded-For must not
    # be able to spoof the IP used for login throttling/CAPTCHA.
    if _env_flag('PROXY_FIX', False):
        from werkzeug.middleware.proxy_fix import ProxyFix
        try:
            hops = max(1, int(os.environ.get('TRUSTED_PROXY_HOPS', '1')))
        except ValueError:
            hops = 1
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops,
                                x_host=hops, x_port=hops, x_prefix=hops)
    # S1: fail closed if SECRET_KEY is missing or weak outside of tests.
    # Tests intentionally use short keys, so enforcement is skipped there.
    secret_key = os.environ.get('SECRET_KEY')
    if testing:
        app.config['SECRET_KEY'] = secret_key or os.urandom(64).hex()
    elif _is_weak_secret(secret_key):
        if os.environ.get('SECRET_KEY_ALLOW_WEAK'):
            app.config['SECRET_KEY'] = os.urandom(64).hex()
        else:
            raise RuntimeError(
                "SECRET_KEY is missing or weak. Export a strong SECRET_KEY "
                "(>= 32 random characters) before running outside of tests. "
                "Set SECRET_KEY_ALLOW_WEAK=1 to allow a random per-process key "
                "(not recommended: it invalidates sessions on restart)."
            )
    else:
        app.config['SECRET_KEY'] = secret_key
    database_uri = os.environ.get('DATABASE_URL', 'sqlite:///instant_call_center.db')
    app.config['SQLALCHEMY_DATABASE_URI'] = database_uri
    if database_uri.startswith('sqlite'):
        # M21: wait up to 30s instead of failing immediately on a locked DB.
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'connect_args': {'timeout': 30}}
    app.config['UPLOAD_FOLDER'] = os.environ.get(
        'UPLOAD_FOLDER', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'uploads')
    )
    app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024
    app.config['WTF_CSRF_ENABLED'] = True
    app.config['TESTING'] = testing
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = os.environ.get(
        'SESSION_COOKIE_SAMESITE', 'Lax')
    app.config['SESSION_COOKIE_SECURE'] = _env_flag(
        'SESSION_COOKIE_SECURE', False)
    if os.environ.get('AUDIT_EXPORT_DIR'):
        app.config['AUDIT_EXPORT_DIR'] = os.environ['AUDIT_EXPORT_DIR']

    _configure_logging(app)
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    migrate.init_app(app, db)
    limiter.init_app(app)
    if testing:
        # Each test app starts with an empty rate-limit window; limits still
        # apply within a test that uses the same app instance.
        limiter.reset()
    csrf.init_app(app)

    from app.routes.auth import auth_bp
    from app.routes.cases import cases_bp
    from app.routes.admin import admin_bp
    from app.routes.chat import chat_bp
    from app.routes.reports import reports_bp
    from app.routes.knowledge import knowledge_bp
    from app.routes.health import health_bp
    from app.routes.api import api_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(cases_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(chat_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(knowledge_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(api_bp)
    csrf.exempt(api_bp)

    # F3: force users whose admin-reset password hasn't been changed yet to set a
    # new one before they can use the app. Registered at app scope so it applies
    # to every route (not just auth's), but skips the change-password page itself
    # and static assets to avoid a redirect loop. Logout and 2FA settings are
    # also allowed so a user is never trapped in an account on a shared machine.
    _FORCED_RESET_ALLOWED_ENDPOINTS = {
        'auth.change_password', 'auth.logout', 'auth.two_factor_settings',
    }

    @app.before_request
    def _enforce_forced_password_reset():
        from flask import request, redirect, url_for
        from flask_login import current_user
        if (current_user.is_authenticated
                and getattr(current_user, 'force_password_reset', False)
                and request.endpoint not in _FORCED_RESET_ALLOWED_ENDPOINTS
                and not request.path.startswith('/static')):
            return redirect(url_for('auth.change_password'))

    # M22: correlate a request with its log lines. Callers may supply an ID
    # (trusted proxy/trace header); otherwise we mint one and echo it back.
    @app.before_request
    def _assign_request_id():
        from flask import g, request
        import uuid

        supplied = (request.headers.get('X-Request-ID') or '').strip()
        g.request_id = supplied[:64] if supplied else uuid.uuid4().hex

    @app.after_request
    def _log_request(response):
        from flask import g, request

        request_id = getattr(g, 'request_id', '-')
        response.headers['X-Request-ID'] = request_id
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        response.headers.setdefault(
            'Content-Security-Policy',
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
            "img-src 'self' data: https:; "
            "font-src 'self' data: https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        if request.is_secure:
            response.headers.setdefault(
                'Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        if not request.path.startswith('/static'):
            app.logger.info(
                'request_id=%s method=%s path=%s status=%s remote=%s',
                request_id, request.method, request.path,
                response.status_code, request.remote_addr)
        return response

    # ------------------------------------------------------------------
    # Timezone policy (see Q4 in findings/Case-Tool-Findings.md).
    #
    # Single consistent rule: datetimes are *stored* as naive UTC and are only
    # ever *converted to a wall-clock label* in exactly one place — this
    # `local_fmt` filter. Everything that displays a date/time in a template
    # must go through it; nothing should call .strftime() on a stored datetime
    # directly (that would print the raw UTC label as if it were local time).
    #
    # Conversion is DST-safe: we attach UTC to a naive value (or trust an
    # already-aware one) and let astimezone() do the wall-clock math, so a
    # switch in daylight-saving does not shift the displayed hour.
    # ------------------------------------------------------------------
    @app.template_filter('local_fmt')
    def to_local_fmt(dt, fmt='%Y-%m-%d %H:%M'):
        if dt is None:
            return ''
        from datetime import timezone
        from flask_login import current_user
        # Naive datetimes are stored as UTC; aware ones are used as-is.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        tz_name = None
        try:
            if current_user.is_authenticated:
                tz_name = getattr(current_user, 'timezone', None)
        except Exception:
            tz_name = None
        if tz_name:
            try:
                from zoneinfo import ZoneInfo
                return dt.astimezone(ZoneInfo(tz_name)).strftime(fmt)
            except Exception:
                pass
        return dt.astimezone().strftime(fmt)

    from app.routes.reports import _format_hours
    @app.template_filter('format_hours')
    def to_format_hours(hours):
        return _format_hours(hours)

    # F8: format remaining business hours as "Xh Ym" (or "Overdue"/"N/A") for the
    # SLA/OLA countdown shown in view_case.html.
    @app.template_filter('format_remaining')
    def to_format_remaining(hours):
        if hours is None:
            return 'N/A'
        if hours <= 0:
            return 'Overdue'
        whole = int(hours // 1)
        minutes = int(round((hours - whole) * 60))
        if minutes == 60:  # rounding can push us into the next hour
            whole += 1
            minutes = 0
        return f'{whole}h {minutes:02d}m'

    # The public feature list is opt-in through an environment variable.
    @app.context_processor
    def _site_features():
        return {'marketing_enabled': _env_flag('MARKETING_ENABLED', False)}

    # F7: expose nav badge counts (unread notifications, unassigned cases) and a
    # short recent list for the inline dropdown. Kept cheap: one count query plus
    # one ordered query, only for authenticated users.
    @app.context_processor
    def _nav_counts():
        from flask_login import current_user
        from app.routes.cases import unassigned_case_count
        if not current_user.is_authenticated:
            return {'unread_notification_count': 0, 'unassigned_case_count': 0,
                    'recent_notifications': []}
        from app.models import Notification
        try:
            unread = Notification.unread_count(current_user.id)
            # M3: archived notifications must not reappear in the nav dropdown.
            recent = (Notification.query
                      .filter_by(recipient_id=current_user.id, archived_at=None)
                      .order_by(Notification.created_at.desc())
                      .limit(5).all())
        except Exception:
            unread, recent = 0, []
        return {
            'unread_notification_count': unread,
            'unassigned_case_count': unassigned_case_count(current_user) if current_user.is_staff else 0,
            'recent_notifications': recent,
        }

    # Q2/H13: schema and seed data are applied on the serve path by default,
    # but both are skippable for multi-worker deployments that run
    # `flask db upgrade` + `flask seed` as an explicit release step. Skipped as
    # always during `flask db ...` so CLI migration execution stays authoritative.
    if not _is_flask_db_command() and _env_flag('INIT_DB_ON_START', True):
        _initialize_database(app)
        with app.app_context():
            _seed_initial_data(app)

    @app.cli.command('seed')
    def seed_command():
        """Idempotently seed states, types, categories and org settings."""
        with app.app_context():
            _seed_initial_data(app)
        app.logger.info('Seed data applied')

    # H13: only one process should own the scheduler. Web workers disable it
    # with SCHEDULER_ENABLED=0; scheduler_worker.py enables it in one process.
    if not testing and _env_flag('SCHEDULER_ENABLED', True):
        from apscheduler.schedulers.background import BackgroundScheduler
        from app.scheduler import run_ola_sla_update

        def _purge_cases(ctx_app):
            from app.routes.cases import purge_expired_cases
            with ctx_app.app_context():
                purge_expired_cases(actor_name='scheduler')

        scheduler = BackgroundScheduler()
        scheduler.add_job(
            func=run_ola_sla_update,
            trigger='interval',
            minutes=1,
            args=[app],
            id='ola_sla_updater',
            replace_existing=True,
        )
        # F5/M8: daily retention purge (03:00 UTC). Soft-deleted cases older
        # than the OrgSetting policy are hard-removed. The job stays registered
        # so UI policy changes take effect without a restart; purge_expired_cases
        # is a no-op while retention is disabled (0).
        scheduler.add_job(
            func=_purge_cases,
            trigger='cron',
            hour=3,
            args=[app],
            id='case_retention_purge',
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # M7: daily audit retention (03:05 UTC). Exports old audit rows to CSV
        # before deleting them. Disabled when the retention window is 0.
        def _purge_audit(ctx_app):
            from app.audit_retention import purge_old_logs
            with ctx_app.app_context():
                purge_old_logs(actor_name='scheduler', app=ctx_app)

        scheduler.add_job(
            func=_purge_audit,
            trigger='cron',
            hour=3,
            minute=5,
            args=[app],
            id='audit_retention_purge',
            replace_existing=True,
            misfire_grace_time=3600,
        )
        from app.scheduler import run_scheduled_reports
        scheduler.add_job(
            func=run_scheduled_reports,
            trigger='interval',
            hours=1,
            args=[app],
            id='scheduled_reports',
            replace_existing=True,
        )
        app.scheduler = scheduler  # exposed for introspection/test teardown
        scheduler.start()
        # H13: never replace host signal handlers here — gunicorn/supervisor
        # own shutdown. scheduler_worker.py installs its own handlers and calls
        # scheduler.shutdown() before exiting.

    return app
