# Developer and Contributor Guide

This guide is for people who run, maintain or change the code.
For daily use, see the [Staff Guide](staff-guide.md) and [Admin Guide](admin-guide.md).

## Local setup

CI uses Python 3.13. A recent Python 3 version with a virtual environment is enough for local work.

```bash
make setup          # create .venv and install requirements-dev.txt
cp .env.example .env
```

Set a strong `SECRET_KEY` in `.env`.
You can generate one with:

```bash
python -c "import os; print(os.urandom(32).hex())"
```

Prepare the database and start the app:

```bash
.venv/bin/python -m flask --app run db upgrade
.venv/bin/python -m flask --app run seed
.venv/bin/python -m flask --app run run
```

`flask --app run seed` is idempotent. It creates the default states, types,
categories and organization settings when they are missing.
`ADMIN_CREATE=true` with a strong `ADMIN_PASSWORD` creates the first admin.
Do not keep `ADMIN_CREATE=true` after that account exists.

`create_app()` runs migrations and seed data on startup unless `INIT_DB_ON_START=0` or a `flask db` command is running.
In scripts and tests, set `INIT_DB_ON_START=0` when the caller owns migrations.

## Development checks

```bash
make test           # .venv/bin/python -m pytest -q
make cov            # pytest with coverage report
make check          # migrate, seed and test
make migrate        # flask --app run db upgrade
make seed           # flask --app run seed
```

The full test suite takes about 9 minutes. Run a focused test file while you work:

```bash
.venv/bin/python -m pytest -q tests/test_roadmap_features.py
```

`requirements-dev.txt` includes pytest, pytest-cov and ruff.
You can run `ruff check .` if you want a lint pass.

The test suite uses temporary SQLite databases and the real migration chain.
Keep the existing URLs, schema and migrations compatible.
Add a migration for every schema change.

## Project layout

```text
app/
  __init__.py          app factory, seeding, scheduler setup
  models.py            SQLAlchemy models
  routes/              Flask blueprints
  access.py            group and role access checks
  case_lifecycle.py    shared case assign, resolve and state helpers
  sla.py, ola.py       SLA and OLA timer logic
  timers.py            shared timer helpers
  business_hours.py    business hours, time zones and holidays
  routing.py           routing rules and assignment strategies
  escalation.py        SLA breach escalation
  escalation_rules.py  extra escalation recipients
  reporting.py         report definitions, trends and comparisons
  state_transitions.py state change rules and history
  webhooks.py          signed outbound webhook dispatch
  reply_tokens.py      per-case Reply-To tokens
  inbound_mail.py      IMAP reply processing
  email.py             SMTP delivery and notifications
  knowledge.py         article and case retrieval for chat
  scheduler.py         scheduled jobs and scheduled CSV reports
  attachments.py       attachment storage and metadata checks
  audit.py             audit log helper
  audit_retention.py   audit export and purge
  auth_security.py     login throttling and CAPTCHA
  crypto.py            SMTP password encryption
templates/             Jinja templates
migrations/versions/   Alembic revisions
scripts/               backup and maintenance scripts
tests/                 pytest suite
docs/                  user and developer guides
```

### Blueprints

| Blueprint | Prefix | Purpose |
|---|---|---|
| `auth` | `/` | Sign in, signup, password reset, two-factor, account settings and API tokens |
| `cases` | `/` | Dashboards, case lists, case actions, attachments, imports, exports and notifications |
| `admin` | `/admin` | Users, groups, settings, routing, SLA policies, webhooks, audit and other admin pages |
| `reports` | `/reports` | Report dashboard and CSV export |
| `knowledge` | `/knowledge` | Public article view and admin article management |
| `chat` | `/chat` | Chat page, conversations, staff chat and health check |
| `api` | `/api/v1` | Bearer-token case API |
| `health` | `/health` | Unauthenticated health check |

Group membership is the access boundary for staff.
Use the helpers in `app/access.py` for case visibility and management checks.
Admins can view and act on all cases.
Customers can view their own cases.

### Timers and business time

Timestamps are stored in UTC. SLA and OLA math uses the organization or group
business time zone, working hours and holiday closures.
The business calendar excludes full-day closures.

An admin can mark a case state to pause the SLA clock.
SLA and OLA targets are frozen on a case when its timer starts, so later
configuration edits do not rewrite running cases.
SLA policies supply the live target by case type, priority, service tier or
customer email. Extra clocks are per-case business-hour counters with pause and
stop support.

### Migrations

Flask-Migrate owns the schema. The initial revision builds the full schema for a
fresh database, and later revisions add features in order.

After a model change:

1. Create a revision under `migrations/versions/`.
2. Test `flask --app run db upgrade` on a fresh database.
3. Run the migration tests and the focused tests for the change.

Keep downgrade paths where practical. The roadmap revision adds tables and
columns and drops those objects on downgrade. Back up databases before rollback.

## Background jobs and workers

The app uses APScheduler inside one process.
Set `SCHEDULER_ENABLED=0` in web workers and run one `scheduler_worker.py` process.

| Job ID | Schedule | Work |
|---|---|---|
| `ola_sla_updater` | Every minute | Recalculate open SLA and OLA timers |
| `case_retention_purge` | Daily at 03:00 UTC | Purge soft-deleted cases past the retention period |
| `audit_retention_purge` | Daily at 03:05 UTC | Export old audit rows to CSV, then purge them |
| `scheduled_reports` | Every hour | Send due scheduled CSV reports |

`scheduler_worker.py` installs its own signal handlers and shuts the scheduler
down cleanly. Web processes do not replace host signal handlers.

For inbound replies, run exactly one poller:

```bash
INBOUND_MAIL_ENABLED=1 SCHEDULER_ENABLED=0 INIT_DB_ON_START=0 \
  python inbound_mail_worker.py
```

The poller needs the `IMAP_*` values. It marks processed messages as seen and
leaves failures unseen for the next poll. Unmatched messages go to
**Admin → Inbound Mail Review**.

## API and webhooks

### Token API

Create a token under **Account → API Tokens**. Tokens are stored as SHA-256
hashes and can be revoked. Send the token as `Authorization: Bearer <token>`.

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/cases` | List cases. Optional query values: `status`, `group_id`, `assignee_id`, `limit` (1 to 100, default 25) |
| `POST` | `/api/v1/cases` | Create a case. Required JSON: `title`, `description`. Optional: `priority`, `case_type`, `category`, `service_tier`, `submitted_for`, `submitted_for_email` |
| `GET` | `/api/v1/cases/<id>` | Get one case |
| `POST` | `/api/v1/cases/<id>/comments` | Add a comment. Required JSON: `content`. Optional: `is_internal` (staff only) |
| `POST` | `/api/v1/cases/<id>/assign` | Assign a case. Required JSON: `assigned_to_id` |
| `POST` | `/api/v1/cases/<id>/state` | Change state. Required JSON: `state_id`. Optional: `reason` |
| `POST` | `/api/v1/cases/<id>/resolve` | Resolve a case. Required JSON: `reason` |

Access follows normal group rules. Errors return JSON with an `error` field.

### Session API

`GET /api/cases` returns JSON for the signed-in session user.
It accepts `q`, `status`, `page` and `per_page` (maximum 100).
Staff see cases in their groups. Other users see their own cases.

### Webhooks

Admins register webhook URLs under **Admin → Webhooks**.
The app sends JSON with these headers:

- `X-Case-Event`: event name.
- `X-Case-Signature: sha256=<hex>`: HMAC-SHA256 of the raw request body with the webhook secret.

Events: `case.created`, `case.assigned`, `case.commented`,
`case.state_changed`, `case.resolved`, `case.reopened`, `case.transferred`,
`case.breached`, or `*` for all events.
The app sends each event once and does not retry a failed call.

## Configuration reference

Copy `.env.example` to `.env` and review every value.
The app refuses to start in production with a short or placeholder `SECRET_KEY`.

| Variable | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | *(required)* | Session and CSRF signing key. Must be 32 or more random characters and not a placeholder. |
| `SECRET_KEY_ALLOW_WEAK` | false | Local development escape hatch. Uses a random per-process key. |
| `DATABASE_URL` | `sqlite:///instant_call_center.db` | SQLAlchemy database URL. |
| `UPLOAD_FOLDER` | `uploads` | Attachment storage folder. |
| `ATTACHMENT_SCAN_COMMAND` | *(unset)* | Optional scanner command, such as `clamdscan --fdpass`. A non-zero exit rejects the upload. |
| `INBOUND_MAIL_ENABLED` | false | Enable the separate IMAP reply worker. |
| `IMAP_HOST` / `IMAP_PORT` / `IMAP_USERNAME` / `IMAP_PASSWORD` | *(required when enabled)* | Mailbox credentials for the inbound worker. |
| `IMAP_USE_SSL` / `IMAP_MAILBOX` / `INBOUND_MAIL_QUERY` | true / `INBOX` / `UNSEEN` | IMAP transport, mailbox and search selector. |
| `INBOUND_POLL_INTERVAL_S` / `INBOUND_MAX_ATTACHMENTS` | 60 / 5 | Poll interval in seconds and maximum stored reply attachments. |
| `LOG_FILE` | *(unset)* | Optional rotating request log, 10 MB by 5 files. Stderr logging stays on. |
| `SCHEDULER_ENABLED` | true | Set `0` in web workers so only one scheduler process runs jobs. |
| `INIT_DB_ON_START` | true | Set `0` when a release step runs migrations and seed. |
| `ADMIN_CREATE` | false | Create the initial admin on startup. |
| `ADMIN_PASSWORD` | *(unset)* | Password for that initial admin. Must be strong. Use single quotes in `.env` if it contains `$`. |
| `ALLOW_SELF_REGISTRATION` | true | Set to `false` to require admin-created accounts. |
| `MARKETING_ENABLED` | false | Show the features list on the public landing and login pages. |
| `FLASK_DEBUG` | false | Flask debug mode. |
| `FLASK_RUN_HOST` / `FLASK_RUN_PORT` | `0.0.0.0` / `5000` | `flask run` bind address and port. |
| `CASE_RETENTION_DAYS` | 365 | Seeds deleted-case retention on migration. Edit it later in Organization Settings. `0` disables it. |
| `STUCK_SLA_PAUSE_HOURS` | — | Recover SLA timers that stay paused too long. |
| `SMTP_ENCRYPTION_KEY` | *(unset)* | Fernet key for stored SMTP passwords. Without it, passwords are stored in plaintext. |
| `SMTP_ENCRYPTION_REQUIRED` | false | Fail closed when the key is missing or a stored password cannot be decrypted. |
| `EMAIL_ENABLED` | true | Set to `false` to disable delivery and report the status honestly. |
| `SMTP_TIMEOUT_S` / `SMTP_MAX_RETRIES` | 10 / 1 | Connection timeout and bounded retries for SMTP. |
| `LOGIN_FAIL_WINDOW_MIN` / `LOGIN_FAIL_MAX_ROWS` / `LOGIN_FAIL_HARD_CAP` | — | Failed-login tracking window and limits. |
| `LOGIN_FAIL_DELAY_BASE_S` / `LOGIN_FAIL_DELAY_MAX_S` / `LOGIN_FAIL_COOLDOWN_S` | — | Progressive login delays. |
| `LOGIN_CAPTCHA_AFTER` / `LOGIN_CAPTCHA_TTL_S` | — | When CAPTCHA starts and how long a challenge lasts. |
| `LLAMA_CPP_USER_URL` / `LLAMA_CPP_STAFF_URL` | local llama.cpp | Chat completion endpoints for users and staff. |
| `CHAT_MODEL` / `CHAT_TEMPERATURE` / `CHAT_MAX_TOKENS` / `CHAT_TIMEOUT_S` | `local-model` / `0.7` / `1024` / `30` | Chat backend tuning. `CHAT_TEMPERATURE` is in tenths, so `7` means 0.7. |
| `CHAT_USER_SYSTEM_PROMPT` / `CHAT_STAFF_SYSTEM_PROMPT` | built-in defaults | Base prompts for user and staff chat. |
| `CHAT_CONTEXT_MESSAGES` | 20 | Maximum prior messages replayed per turn. |
| `CHAT_HISTORY_RETENTION_DAYS` | 30 | Age at which saved conversations are purged. |
| `KB_PER_PAGE` | 12 | Articles per page in knowledge browse and search. |
| `RAG_MAX_ARTICLE_DOCS` / `RAG_MAX_CASE_DOCS` | 200 / 500 | Caps on articles and resolved cases indexed for chat. |
| `RAG_MAX_CONTEXT_CHARS` / `RAG_MAX_DOC_CHARS` | 6000 / 1500 | Maximum prompt text per turn and per excerpt. |
| `RAG_CACHE_TTL_S` | 300 | Life of the in-process retrieval index. Edits invalidate it sooner. |
| `CASE_PER_PAGE` | 25 | Cases per page, maximum 100. CSV exports are not truncated. |
| `AUTH_TOKEN_TTL_MIN` | 30 | Life in minutes of password-reset and verification links. |
| `PROXY_FIX` | false | Trust forwarded headers. Set `true` only behind a trusted reverse proxy. |
| `TRUSTED_PROXY_HOPS` | 1 | Trusted proxy hop count for `PROXY_FIX`. |
| `SESSION_COOKIE_SECURE` | false | Send session cookies only over HTTPS. |
| `SESSION_COOKIE_SAMESITE` | Lax | Session cookie SameSite value. |
| `HTTP_PORT` / `WEB_CONCURRENCY` / `KEEP_BACKUPS` | 5000 / 2 / 14 | Docker Compose host port, gunicorn workers and backup retention. |
| `AUDIT_EXPORT_DIR` | *(unset)* | Folder for audit retention export files. |

SMTP host, port, credentials, encryption, organization working hours and the
IANA business time zone live in the database. Set them under
**Admin → Organization Settings**. Group OLA hours and time zones are set on each
group. Full-day closures are under **Admin → Holidays / Closures**.

Timer timestamps are UTC in the database. The business time zone is applied when
the app computes elapsed business hours, so daylight saving changes stay correct.

## Deployment and operations

### Process ownership

A single process can start as-is: migrations, seed data and the scheduler run in
`create_app()`. For multiple workers, separate the roles:

```bash
flask --app run db upgrade
flask --app run seed
SCHEDULER_ENABLED=0 INIT_DB_ON_START=0 gunicorn -w 4 run:app
SCHEDULER_ENABLED=1 python scheduler_worker.py &
```

Run exactly one scheduler. Web processes never own the scheduler or its signal handlers.
For SQLite, `gunicorn -w 1 run:app` is also safe.

### Docker Compose

The Compose stack keeps durable state in a named `case-data` volume at `/data`.
It runs as a non-root user and splits roles:

- `release`: one-shot `flask db upgrade` and `flask seed` with `INIT_DB_ON_START=0`.
- `web`: gunicorn with `WEB_CONCURRENCY` workers and `SCHEDULER_ENABLED=0`.
- `scheduler`: the single job and retention owner.
- `inbound-mail`: optional IMAP poller behind the `mail` profile.
- `backup`: on-demand `scripts/backup.py` behind the `backup` profile.

```bash
cp .env.example .env
# Set a strong SECRET_KEY. On the first boot only, set ADMIN_CREATE=true
# and ADMIN_PASSWORD. Then set ADMIN_CREATE=false and restart.
docker compose up -d --build
curl http://localhost:5000/health
```

Compose overrides `DATABASE_URL`, `DB_PATH`, `UPLOAD_FOLDER`, `BACKUP_DIR`,
`INIT_DB_ON_START` and `SCHEDULER_ENABLED` so containers use the volume and do
not race migrations. Services wait for `release` to finish.
`GET /health` is the container health check.

Optional services:

```bash
docker compose --profile mail up -d
docker compose --profile backup run --rm backup
```

Backups go to `/data/backups` in the same volume. Copy the volume off-host with
your normal backup tooling. `docker compose down` keeps the volume. Add `-v` only
when you mean to delete the database and uploads.

Without Compose, build with `docker build -t instantcasemanagement .` and
bind-mount `/data`. Keep the release and scheduler roles separate as above.

### SQLite and health

SQLite connections enforce foreign keys, use a 30-second busy timeout and WAL
mode. WAL still allows one writer at a time. For more concurrency, move to
PostgreSQL and add indexes on the busiest case columns.

`GET /health` is unauthenticated and returns JSON with database status: `200`
when healthy and `503` when the database query fails.
Every response carries `X-Request-ID`. A client may supply its own ID, up to 64
characters, to match logs. Set `LOG_FILE` for a rotating request log, or send
stderr to your log collector. No error-monitoring SDK is bundled.

### Backups and restore

Take the SQLite file and `uploads/` together with the bundled script:

```bash
DB_PATH=instance/instant_call_center.db \
UPLOAD_FOLDER=uploads BACKUP_DIR=backups KEEP_BACKUPS=14 \
python scripts/backup.py
```

The script uses the SQLite online backup API. It writes
`instant_call_center_<UTC timestamp>.db` and `uploads_<timestamp>.tar.gz`, then
prunes old pairs. A cron example:

```cron
0 2 * * * cd /path/to/app && /path/to/.venv/bin/python scripts/backup.py >> backups/backup.log 2>&1
```

To restore, stop the app, replace the database file, unpack the matching uploads
archive, then start the app. For PostgreSQL, use `pg_dump` and the same uploads
archive.

### Web security and TLS

When a reverse proxy ends HTTPS, set `PROXY_FIX=true` and
`SESSION_COOKIE_SECURE=true`.
The app sends HSTS only on HTTPS requests and sends Content-Security-Policy,
X-Frame-Options, X-Content-Type-Options and Referrer-Policy headers on every
response.

## CI

`.github/workflows/ci.yml` runs on push and pull request.
It installs `requirements-dev.txt`, runs `flask db upgrade` and `flask seed` on
a fresh SQLite database, then runs `python -m pytest -q` with Python 3.13.

## Contribution notes

- Keep existing URLs, API paths, schema and data compatible.
- Add a migration for schema changes. Do not edit old revisions in place.
- Add or update focused tests for behavior changes.
- Keep user-facing text short and clear.
- Keep new assets local. Bootstrap and Font Awesome are vendored under `app/static/vendor/`.
- Do not commit `.env`, secrets, database files or uploads.
- Update the staff or admin guide when a UI workflow changes.
