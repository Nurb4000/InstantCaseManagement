# InstantCaseManagement

A simple, self-hosted web-based case management tool for small teams.

Python + Flask with SQLite by default (SQLAlchemy makes another backend possible).
Gunicorn is supported for larger installs, and a Docker Compose stack is included
for single-host deploys; see [Deployment](#deployment).

## Guides

- [Staff guide](docs/staff-guide.md): daily work with cases, saved views, tags,
  clocks, reports, notifications and API tokens.
- [Admin guide](docs/admin-guide.md): users, groups, routing, SLA policies,
  escalation, inbound mail review, webhooks, scheduled reports and audit tools.

## Features

| Area | What it does |
|---|---|
| Accounts | Signups (optionally disabled, email verification required before case submission — M19), manual user creation, staff/admin roles, group memberships, progressive CAPTCHA (answers stored server-side, M20), login throttling, expiring/rate-limited TOTP step with replay protection (M20), TOTP two-factor auth with single-use recovery codes and an audited admin override (H10), self-service password reset by email (H9), forced password change after an admin reset |
| Offboarding (M13) | Disable a user in one click: login and existing sessions stop working immediately, open cases move to a chosen active colleague (or become unassigned), group memberships/manager links are cleared and the action is audited. Disabled users are filterable and can be reactivated; they never appear as assignees. Deleting a group referenced by cases/routing rules requires an explicit replacement group |
| Cases | Submit, assign, transfer, take ownership, classify by type/category, track state, private file attachments (L5: type/size/SHA-256 metadata, optional scanner, replace/remove with an audit trail), public comments and staff-only internal notes, email customer, priority P1–P5 with globally consistent triage-first ordering; case lists are paginated with indexed filters, and CSV exports stream in batches (M24); possible duplicates can be linked, reviewed and merged (M2) |
| Inventory (N1) | Admin-managed items with a globally unique name, owning workgroup, location/notes and hidden flag; a case can link one optional item, shown with its workgroup on the case page. Items are selectable on submit/edit, list filtering is by workgroup, deleting an item clears case links, and deleting a workgroup requires reassignment of its items |
| Routing (H6) | Admin-configurable rules match type/category/priority/submitter to a group and optional assignee; precedence + specificity decide, Triage is the fallback, and the chosen rule is audited |
| State transitions (M10) | Admin-configurable from&nbsp;&rarr;&nbsp;to rules (allowed roles, reason required, allow/forbid); shared guard for single and bulk edits, structured history on the case timeline, plus audit and notification on every change |
| Dashboards | One canonical case list with shared priority/state/SLA/OLA filters and columns; searchable/sortable/resizable tables |
| SLA / OLA | Business-hours-based resolution timer (SLA) and group pickup timer (OLA), countdown colours, pause/resume, breach events and notifications. Targets are frozen per case at timer start so later config edits never rewrite history (M1). **SLA pauses in any state an admin marks "Pause SLA clock" (seeded defaults: "Waiting on Customer", "Waiting on Vendor", "Waiting on Resolution Approval")**. Organization and per-group business timezones (M12) make windows local to the team; DST transitions count real hours, and full-day holidays/closures are excluded from SLA/OLA and reports |
| Reporting (F1/M6) | Volume by day/week/month with group/assignee/type/priority/status/SLA-bucket/date/deleted filters shared by view and export; clickable breakdowns that drill into the matching cases; open breach and at-risk counters; business-hours first-response and resolution times (median + p90, system/workflow comments excluded); CSV export carries the active filters and one reconciliable row per case with a date-stamped filename |
| Audit trail (F2/M7) | Administrative and case actions recorded with actor/target/details; filter by action, target, actor and UTC date range, paginated view, CSV export uses the same filters. Configurable retention exports old rows to CSV before purging; admin login history view/export with shared filters |
| Notifications (F7) | In-app notification centre with unread nav badge, 11 workflow event types, unread/read/archived filters and case links; per-user channel and event preferences under the account menu |
| Bulk operations (F9) | Bulk state change, assign, priority, transfer, unassign, reopen, resolve, export-selected and delete |
| CSV import/export (M5/L4/N1) | One 21-column export shape for every case list (including `Submitted For Email` and optional `Inventory Item`, resolved by unique name on import); downloadable template; preview reports all skipped rows and can export the full error report; imports preserve status, priority, dates, SLA/OLA status/pause counters and restore exported clocks; batch commits atomically |
| Soft delete & retention (F5/M8) | Deleted-cases view with restore, eligible-case preview and typed-confirmation purge; automatic retention policy configured in Organization Settings (0 disables); purge detaches notifications/email logs and logs a summary |
| Duplicate detection (F6/M2) | Warns on near-identical submissions with links; override with a reason, review overrides, merge duplicates (moving comments/attachments/events), and skip or flag duplicate CSV rows before import |
| Knowledge base & chat (F11/M14/M15/M16/L1) | Admin-authored articles, promotion of resolved cases to drafts, llama.cpp chat grounded in published articles (and resolved cases for staff), configurable model/prompts, an admin-only backend health probe, per-user server-side conversations with retention and deletion, cached BM25 retrieval with configurable caps/caching, an admin retrieval-diagnostics panel, and clickable source links on grounded answers; 2FA setup offers a scannable QR alongside the manual key |
| Email & notifications (M3/M18/L6) | In-app notifications with preferences, SMTP notifications with explicit delivery status, admin test email, filterable outbox with resend, editable/previewable email templates and optional at-rest encryption enforcement |
| Email (L4) | Outgoing mail via SMTP: assignment notices, comments, SLA events, resolution summaries, "email customer" from a case. On-behalf submissions can supply a validated customer address separate from the display name; legacy address-like names still work |
| Inbound mail (H15) | Optional IMAP worker turns replies into case comments: per-case `Reply-To` tokens, `[Case #N]` subject tags or `In-Reply-To` Message-IDs route them, duplicates are dropped by Message-ID, supported attachments are stored with L5 metadata, and received mail is shown with direction/sender/body on the case page. Unmatched messages wait in **Admin → Inbound Mail Review**. Disabled unless explicitly enabled |
| API and webhooks | Personal API tokens and bearer-authenticated `/api/v1` case endpoints, plus signed outbound webhooks (HMAC-SHA256). Webhook events: `case.created`, `case.assigned`, `case.commented`, `case.state_changed`, `case.resolved`, `case.reopened`, `case.transferred`, `case.breached` or all events |
| Case workflow tools | Saved case views (personal or shared with staff), tags, comment and attachment search, case watchers, staff `@mentions`, extra named case clocks, and quick customer updates |
| SLA automation and workload | SLA policies by priority/type/service tier/customer, escalation rules by threshold and recipient role, workload view, and least-load/round-robin routing strategies |
| Extra reporting | Report trends, period comparison, metric definitions, as-of dates, and scheduled CSV reports by email |
| Display preferences | Dark, light and high-contrast themes, per-user display timezone, visible SLA/OLA status text and accessible labels; Bootstrap and Font Awesome assets are vendored locally so the UI works offline |

### Inventory (N1)

Inventory is a lightweight catalogue of items your team supports, not a stock
count. Admins manage it under **Admin → Inventory**: create items with a globally
unique name, an owning workgroup, optional location and notes, and a hidden flag.
The list can be filtered by workgroup.

On **Submit Case** and **Edit Case**, the optional **Inventory Item** selector
shows each item with its owning workgroup (for example, `Portable scanner 01
(Triage)`). The case page displays the linked item and workgroup so assignees can
see which team owns it. Hidden items disappear from new selections but remain on
cases already linked to them until the link is cleared.

Deleting an item clears its case links (and is audited). Deleting a workgroup
requires reassigning its inventory items to another group; the group detail page
warns when items are affected. CSV exports include a final `Inventory Item`
column, and imports resolve it by the unique item name — unknown names are
skipped in preview rather than creating catalogue entries implicitly.

## Quick start

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

cp .env.example .env
# Generate a SECRET_KEY and set ADMIN_CREATE / ADMIN_PASSWORD (see below)
python -c "import os; print(os.urandom(32).hex())"

flask db upgrade          # mandatory: the schema is built by Flask-Migrate
flask run                 # or: gunicorn -w 1 'run:app' -b 0.0.0.0:5000
```

`create_app()` also calls `flask db upgrade` on startup, but running it explicitly
as a release step is recommended so schema errors surface before the web process
starts. On first launch an admin account is created **only** when `ADMIN_CREATE`
is truthy _and_ `ADMIN_PASSWORD` is a strong password (12+ characters with upper,
lower, number and symbol). If either is missing or weak, no admin is created and
an error is logged — there is no default admin password.

### Tests

```bash
python -m pytest -q
```

The suite builds temporary SQLite databases through the real migration path.

## Configuration

Copy `.env.example` to `.env` and review every value. The application refuses to
start in production with a short or placeholder `SECRET_KEY`.

| Variable | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | *(required)* | Session/CSRF signing key. Must be 32+ random characters and not a placeholder |
| `SECRET_KEY_ALLOW_WEAK` | false | Escape hatch for local development only |
| `DATABASE_URL` | `sqlite:///instant_call_center.db` | SQLAlchemy database URL |
| `UPLOAD_FOLDER` | `uploads` | Attachment storage directory |
| `ATTACHMENT_SCAN_COMMAND` | *(unset)* | Optional scanner command (e.g. `clamdscan --fdpass`); a non-zero exit rejects an upload (L5) |
| `INBOUND_MAIL_ENABLED` | false | Enable the separate IMAP reply worker (H15) |
| `IMAP_HOST` / `IMAP_PORT` / `IMAP_USERNAME` / `IMAP_PASSWORD` | *(required when enabled)* | Mailbox credentials for the inbound worker |
| `IMAP_USE_SSL` / `IMAP_MAILBOX` / `INBOUND_MAIL_QUERY` | true / `INBOX` / `UNSEEN` | IMAP transport, mailbox and search selector |
| `INBOUND_POLL_INTERVAL_S` / `INBOUND_MAX_ATTACHMENTS` | 60 / 5 | Poll cadence and maximum stored reply attachments |
| `LOG_FILE` | *(unset)* | Optional rotating (10 MB × 5) request log; stderr logging always stays on |
| `SCHEDULER_ENABLED` | true | Set `0` in web workers so only the dedicated scheduler process runs jobs |
| `INIT_DB_ON_START` | true | Set `0` when schema/seed are applied by the release step instead |
| `ADMIN_CREATE` | false | Create the initial admin on startup |
| `ADMIN_PASSWORD` | *(unset)* | Password for that initial admin; must be strong |
| `ALLOW_SELF_REGISTRATION` | true | Set to `false` to require admin-created accounts |
| `MARKETING_ENABLED` | true | Enables the marketing/footer toggle |
| `FLASK_DEBUG` | false | Flask debug mode |
| `FLASK_RUN_HOST` / `FLASK_RUN_PORT` | `0.0.0.0` / `5000` | `flask run` bind address |
| `CASE_RETENTION_DAYS` | 365 | Seeds the Organization Settings deleted-case retention on migration; afterwards edit the setting in the UI (`0` disables) |
| `STUCK_SLA_PAUSE_HOURS` | — | Recover SLA timers left paused for too long |
| `SMTP_ENCRYPTION_KEY` | *(unset)* | Fernet key for encrypting stored SMTP passwords; without it passwords are stored in plaintext |
| `SMTP_ENCRYPTION_REQUIRED` | false | Fail closed when the encryption key is missing or cannot decrypt a stored password (otherwise degradation is logged loudly) |
| `EMAIL_ENABLED` | true | Set to `false` to disable delivery entirely and report it honestly |
| `SMTP_TIMEOUT_S` / `SMTP_MAX_RETRIES` | 10 / 1 | Connection timeout and bounded retries for SMTP sends |
| `LOGIN_FAIL_WINDOW_MIN` / `LOGIN_FAIL_MAX_ROWS` / `LOGIN_FAIL_HARD_CAP` | — | Failed-login tracking window and caps |
| `LOGIN_FAIL_DELAY_BASE_S` / `LOGIN_FAIL_DELAY_MAX_S` / `LOGIN_FAIL_COOLDOWN_S` | — | Progressive login delays |
| `LOGIN_CAPTCHA_AFTER` / `LOGIN_CAPTCHA_TTL_S` | — | When CAPTCHA kicks in and how long a challenge lives |
| `LLAMA_CPP_USER_URL` / `LLAMA_CPP_STAFF_URL` | local llama.cpp | Chat completion endpoints for end users and staff |
| `CHAT_MODEL` / `CHAT_TEMPERATURE` / `CHAT_MAX_TOKENS` / `CHAT_TIMEOUT_S` | `local-model` / `0.7` / `1024` / `30` | Chat backend tuning (`CHAT_TEMPERATURE` is in tenths, e.g. `7` = 0.7); admin-only `/chat/health` shows the active settings and backend status |
| `CHAT_USER_SYSTEM_PROMPT` / `CHAT_STAFF_SYSTEM_PROMPT` | built-in defaults | Base prompts for the user/staff chat endpoints |
| `CHAT_CONTEXT_MESSAGES` | 20 | Maximum prior messages replayed to the backend per turn |
| `CHAT_HISTORY_RETENTION_DAYS` | 30 | Age at which saved server-side conversations are purged |
| `KB_PER_PAGE` | 12 | Articles per page in the knowledge-base browse/search views |
| `RAG_MAX_ARTICLE_DOCS` / `RAG_MAX_CASE_DOCS` | 200 / 500 | Upper bounds on articles/resolved cases indexed for chat grounding; cap hits are logged and shown in `/admin/retrieval` |
| `RAG_MAX_CONTEXT_CHARS` / `RAG_MAX_DOC_CHARS` | 6000 / 1500 | Maximum prompt grounding text per conversation turn and per source excerpt |
| `RAG_CACHE_TTL_S` | 300 | Lifecycle of the in-process retrieval index; edits to articles/cases invalidate it earlier |
| `CASE_PER_PAGE` | 25 | Cases per page (max 100) on dashboards and the all-cases list; CSV exports are streamed in batches and are never truncated by this limit |
| `FLASK_ENV` | — | Present in the example file for compatibility; ignored by Flask 3 |
| `AUTH_TOKEN_TTL_MIN` | 30 | Lifetime in minutes of password-reset / verification links |
| `PROXY_FIX` | false | Set to `true` only when the app is behind a trusted reverse proxy; enables `ProxyFix` so throttling sees the real client IP |
| `TRUSTED_PROXY_HOPS` | 1 | Number of trusted proxy hops for `PROXY_FIX` (applies to `X-Forwarded-For`/`Proto`/`Host`/`Port`/`Prefix`) |

SMTP host, port, credentials, encryption, org working hours and the IANA business
timezone are configured in the web UI under **Admin → Organization Settings** and
stored in the database. Group-level OLA hours/timezones are set on each group;
full-day closures (global or group-specific) are managed under **Admin → Holidays /
Closures**. All timer timestamps remain UTC in the database; the business timezone
is applied only when computing elapsed business hours, so DST changes are correct.

## Case API

`GET /api/cases` returns JSON for the logged-in user (session auth):

| Parameter | Default | Meaning |
|---|---|---|
| `q` | — | Case-insensitive substring of title or description |
| `status` | — | Exact status, e.g. `open` or `resolved` |
| `page` / `per_page` | `1` / `20` | Pagination; `per_page` is capped at 100 |

Response: `{ "page": 1, "per_page": 20, "total": 42, "pages": 3, "cases": [...] }`.
Staff only see cases in their groups; everyone else sees only cases they
submitted. Soft-deleted cases are excluded.

### Token API (`/api/v1`)

Create a token under **Account → API Tokens**. Send it as
`Authorization: Bearer <token>`. Tokens are stored as SHA-256 hashes and can be
revoked. Endpoints: `GET /api/v1/cases`, `POST /api/v1/cases`,
`GET /api/v1/cases/<id>`, `POST /api/v1/cases/<id>/comments`,
`POST /api/v1/cases/<id>/assign`, `POST /api/v1/cases/<id>/state`, and
`POST /api/v1/cases/<id>/resolve`. Permissions follow the normal group rules.

Admins can register webhook URLs under **Admin → Webhooks**. Events are sent as
JSON with `X-Case-Event` and `X-Case-Signature: sha256=<hmac>` headers.

## Deployment

### Upgrade notes

Run `flask --app run db upgrade` before starting the new version. The roadmap
migration adds new tables/columns only; `flask --app run db downgrade` reverses
it by dropping those new objects, so back up the database and uploads first if
you need a rollback path. Existing URLs and data stay compatible.

### Docker Compose (N2)

A Compose stack is included for a single host. It keeps durable state (SQLite
database, uploads and backups) in a named `case-data` volume mounted at `/data`,
runs as a non-root user, and splits roles exactly like the manual deployment:

- `release` — one-shot `flask db upgrade` + `flask seed` with `INIT_DB_ON_START=0`;
- `web` — gunicorn with `WEB_CONCURRENCY` workers (default `2`) and
  `SCHEDULER_ENABLED=0`;
- `scheduler` — the single job/retention owner;
- `inbound-mail` — optional IMAP poller behind the `mail` profile;
- `backup` — on-demand `scripts/backup.py` behind the `backup` profile.

```sh
cp .env.example .env
# Set a strong SECRET_KEY. On the very first boot only, set ADMIN_CREATE=true
# and a strong ADMIN_PASSWORD; after the admin exists set ADMIN_CREATE=false
# again and restart.
docker compose up -d --build
curl http://localhost:5000/health
```

`HTTP_PORT` (default `5000`) and `WEB_CONCURRENCY` (default `2`) may be set in
`.env`. Compose overrides `DATABASE_URL`, `DB_PATH`, `UPLOAD_FOLDER`,
`BACKUP_DIR`, `INIT_DB_ON_START` and `SCHEDULER_ENABLED` so containers use the
volume and never race migrations. Every long-lived service waits for `release`
to complete successfully, and `GET /health` is the container healthcheck.

Optional services:

```sh
docker compose --profile mail up -d          # requires IMAP_* values in .env
docker compose --profile backup run --rm backup
```

Backups are written to `/data/backups` inside the same volume; copy the volume
off-host with your normal volume backup tooling. `docker compose down` preserves
the named volume — add `-v` only when you intentionally want to destroy the
database and uploads. Without Compose, build with `docker build -t
instantcasemanagement .` and bind-mount `/data`, keeping the release/scheduler
separation described below.

- **Process ownership (H13):** a single-process install can just start the app —
  migrations, seed data and the scheduler run in `create_app()`. For multiple
  workers, run migrations and seeding once as a release step, then start exactly
  one scheduler process and keep the scheduler out of every web worker:

  ```sh
  flask --app run db upgrade
  flask --app run seed                 # idempotent; seeds states/types/categories
  SCHEDULER_ENABLED=0 INIT_DB_ON_START=0 gunicorn -w 4 run:app
  SCHEDULER_ENABLED=1 python scheduler_worker.py &   # exactly one
  ```

  `scheduler_worker.py` owns its SIGTERM/SIGINT handlers and shuts the scheduler
  down gracefully; web processes never replace the host's signal handlers. For
  SQLite, `gunicorn -w 1 run:app` is also safe. Set `INIT_DB_ON_START=0` in any
  process that must not race the release step.
  To enable inbound replies (H15), run exactly one poller with the IMAP
  credentials exported from the environment:

  ```sh
  INBOUND_MAIL_ENABLED=1 SCHEDULER_ENABLED=0 INIT_DB_ON_START=0 \
    python inbound_mail_worker.py &
  ```

  It uses `INBOUND_POLL_INTERVAL_S`, marks successfully processed messages as
  seen and leaves failures unseen for the next poll.
- SQLite connections enforce declared foreign keys, use a 30-second busy timeout
  and WAL mode (M21). WAL still allows only one writer at a time; for concurrency
  beyond a small team, move to PostgreSQL and add explicit indexes on the busiest
  `case` columns.
- Health check: `GET /health` is unauthenticated and returns JSON with database
  status (`200` when healthy, `503` when the DB query fails). Every response
  carries an `X-Request-ID` header; clients may supply their own ID (max 64
  characters) to correlate logs. Set `LOG_FILE` for a rotating request log, or
  send stderr to your log collector. Optional error monitoring (e.g. Sentry) can
  be attached by the host; no SDK is bundled.
- **Backups (M22):** durable state is the SQLite file plus `uploads/`. Take both
  together with the bundled script (safe while the app is running):

  ```sh
  DB_PATH=instance/instant_call_center.db \
  UPLOAD_FOLDER=uploads BACKUP_DIR=backups KEEP_BACKUPS=14 \
  python scripts/backup.py
  ```

  It writes `instant_call_center_<UTC timestamp>.db` (SQLite online backup) and
  `uploads_<timestamp>.tar.gz`, then prunes older pairs. A simple cron entry:
  `0 2 * * * cd /path/to/app && /path/to/.venv/bin/python scripts/backup.py >> backups/backup.log 2>&1`.
  To restore, stop the app, replace the DB file and unpack the matching uploads
  archive, then restart. For PostgreSQL, use `pg_dump` plus the same uploads
  archive.

## Access and TLS notes

Group membership is the access boundary for non-admin staff. Staff can view
and act on cases in their groups and cases assigned to them; admins can view
and act on all cases. Customers can view their own cases. Duplicate warnings
only compare against cases the submitter is allowed to see.

When a reverse proxy terminates HTTPS, set `PROXY_FIX=true` and
`SESSION_COOKIE_SECURE=true`. The app sends HSTS only on HTTPS requests and
sends Content-Security-Policy, X-Frame-Options, X-Content-Type-Options and
Referrer-Policy headers on every response.

## Development / CI

```sh
make setup     # create .venv and install requirements-dev.txt
make test      # .venv/bin/python -m pytest -q
make cov       # pytest with coverage report
make check     # migrations + seed + tests
make migrate   # flask --app run db upgrade
make seed      # flask --app run seed
```

`requirements.txt` pins every runtime dependency (including gunicorn) and
`requirements-dev.txt` adds pytest/pytest-cov/ruff. `.github/workflows/ci.yml`
installs the dev requirements, smoke-tests a fresh database with
`flask db upgrade` + `flask seed`, then runs the full suite.
