# InstantCaseManagement

A simple, self-hosted case management tool for small support teams.

It runs on Python and Flask. SQLite is the default database, and SQLAlchemy allows another database backend.
Gunicorn is supported for larger installs. A Docker Compose stack is included for a single-host deploy.

## Guides

- [Staff guide](docs/staff-guide.md) — daily case work, search, tags, saved views, clocks, reports and API tokens.
- [Admin guide](docs/admin-guide.md) — users, groups, routing, SLA policies, escalation, inbound mail, webhooks and audit tools.
- [Developer and contributor guide](docs/developer-guide.md) — local setup, tests, migrations, architecture, full configuration reference and deployment details.
tin
## Main features

| Area | What it does |
|---|---|
| Accounts and access | Local accounts, staff and admin roles, groups, optional email verification and self-registration, two-factor login, password reset, login throttling and user offboarding. |
| Cases | Submit, assign, transfer, track state and priority, set an SLA/OLA target, add comments, internal notes, attachments, tags and extra clocks. Soft delete, restore and merge duplicates are included. |
| Workflow and automation | Routing rules with fixed, least-load and round-robin assignment, SLA policies, escalation rules, saved views, watchers, staff mentions, quick customer updates and workload view. |
| Reporting | Filterable dashboard, trends, period comparison, metric definitions, as-of dates, clickable drill-downs, CSV export and scheduled CSV reports by email. |
| Communication | SMTP email, case reply threading, inbound IMAP replies, a review queue for unmatched mail, in-app notifications and email templates. |
| Knowledge and chat | A knowledge base, a local llama.cpp chat helper grounded in articles and resolved cases, and admin diagnostics. |
| API and webhooks | Personal bearer tokens for `/api/v1` case endpoints and signed outbound webhooks for case events. |
| Administration | Organization settings, users, groups, inventories, holidays, state transitions, imports, audit log, login history, retention and backup support. |
| Interface | Dark, light and high-contrast themes, per-user display time zone, accessible labels and locally stored assets. |

The staff and admin guides cover the operating steps for each area.

## Quick start

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

cp .env.example .env
# Set SECRET_KEY in .env. For the first start, also set ADMIN_CREATE=true
# and a strong ADMIN_PASSWORD.
python -c "import os; print(os.urandom(32).hex())"

flask --app run db upgrade
flask --app run seed
flask --app run run
```

Open `http://localhost:5000`.

The first admin is created only when `ADMIN_CREATE` is on and `ADMIN_PASSWORD` is strong.
The admin username is `admin` in lowercase. Usernames are case-sensitive on login, so use `admin`, not `Admin`.
A strong password has 6 or more characters, with upper and lower case letters, a number and a symbol.
Put `ADMIN_PASSWORD` in single quotes in `.env` so a `$` stays literal.
Set `ADMIN_CREATE=false` after the admin exists.

For a multi-worker or production install, set `INIT_DB_ON_START=0`, run migrations as a release step, and keep the scheduler in one process only.
See the [developer guide](docs/developer-guide.md#deployment-and-operations).

### Tests

```bash
python -m pytest -q
```

The test suite builds temporary SQLite databases through the real migration path.
Local setup, coverage and lint commands are in the [developer guide](docs/developer-guide.md#development-checks).

## Configuration

Copy `.env.example` to `.env` and review every value.
`SECRET_KEY` is required outside tests. The app refuses to start with a short or placeholder key.

Common settings:

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Signs sessions and CSRF tokens. Use 32 or more random characters. |
| `DATABASE_URL` | Database connection. Defaults to `sqlite:///instant_call_center.db`. |
| `UPLOAD_FOLDER` | File attachment folder. Defaults to `uploads`. |
| `ADMIN_CREATE` / `ADMIN_PASSWORD` | Create the first admin on startup. Use only for the first start. |
| `ALLOW_SELF_REGISTRATION` | Set to `false` to require admin-created accounts. |
| `SCHEDULER_ENABLED` / `INIT_DB_ON_START` | Turn the scheduler or startup migration and seed off in web workers. |
| `INBOUND_MAIL_ENABLED` | Turn on the separate IMAP reply worker. Off by default. |
| `PROXY_FIX` / `TRUSTED_PROXY_HOPS` | Trust forwarded headers only behind a trusted reverse proxy. |

SMTP settings, business hours, the business time zone, audit retention and case retention are set in the web UI under **Admin → Organization Settings**.
The full environment reference is in the [developer guide](docs/developer-guide.md#configuration-reference).

## Running with Docker Compose

```bash
cp .env.example .env
# Set SECRET_KEY. On the first boot only, set ADMIN_CREATE=true and ADMIN_PASSWORD.
docker compose up -d --build
curl http://localhost:5000/health
```

The stack runs a one-shot release service, web workers, one scheduler and optional mail and backup services.
State is kept in the `case-data` volume.
`docker compose down` keeps the volume. Add `-v` only when you want to delete the database and uploads.

Optional services:

```bash
docker compose --profile mail up -d
docker compose --profile backup run --rm backup
```

## Upgrade and backup

Run the migration before you start a new version:

```bash
flask --app run db upgrade
```

Back up the database and uploads together:

```bash
DB_PATH=instance/instant_call_center.db \
UPLOAD_FOLDER=uploads BACKUP_DIR=backups KEEP_BACKUPS=14 \
python scripts/backup.py
```

The backup script is safe while the app runs.
For restore steps and PostgreSQL notes, see the [developer guide](docs/developer-guide.md#deployment-and-operations).

## Access and security

Group membership is the access boundary for staff. Staff see cases in their groups and cases assigned to them.
Admins see all cases. Customers see only their own cases.

When a reverse proxy handles HTTPS, set `PROXY_FIX=true` and `SESSION_COOKIE_SECURE=true`.
The app sends security headers on every response.
It sends HSTS only on HTTPS requests.

## API and webhooks

Create a token under **Account → API Tokens**, then send it as `Authorization: Bearer <token>` to `/api/v1`.
Admins can add outbound webhooks under **Admin → Webhooks**.
The endpoint list, event names and signature format are in the [developer guide](docs/developer-guide.md#api-and-webhooks).

## A couple of screenshots

Main interface 
<img width="1366" height="863" alt="image" src="https://github.com/user-attachments/assets/5aeb657f-b2bb-4c40-9351-9373d68026ca" />
Inside a case
<img width="1045" height="888" alt="image" src="https://github.com/user-attachments/assets/b004eb26-14e7-4fcf-a472-dedc83a31ae7" />
Case Submission
<img width="1026" height="653" alt="image" src="https://github.com/user-attachments/assets/b46053f7-de0f-4287-b404-343bb8dfe4c4" />
Full case review/search/export
<img width="1417" height="666" alt="image" src="https://github.com/user-attachments/assets/6af853af-4b52-4651-9b18-179eceb560c9" />
LLM Chat
<img width="1459" height="845" alt="image" src="https://github.com/user-attachments/assets/1e1763f7-d0b4-4606-902b-25190bef48b6" />
Team workload summary
<img width="1411" height="374" alt="image" src="https://github.com/user-attachments/assets/a59f1800-03ed-47ad-9509-a7e99aee2368" />





