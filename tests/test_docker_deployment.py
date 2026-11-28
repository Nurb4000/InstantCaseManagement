"""N2: container assets match the app's release/web/worker process model."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_dockerfile_runs_unprivileged_with_healthcheck():
    text = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    assert text.startswith('FROM python:3.13-slim')
    assert 'USER appuser' in text
    assert '/health' in text
    assert 'gunicorn' in text


def test_compose_separates_release_web_and_workers():
    text = (ROOT / 'docker-compose.yml').read_text(encoding='utf-8')
    for service in ('release:', 'web:', 'scheduler:',
                    'inbound-mail:', 'backup:'):
        assert service in text
    assert 'condition: service_completed_successfully' in text
    assert 'case-data:/data' in text
    assert 'INIT_DB_ON_START: "0"' in text
    assert 'profiles: ["mail"]' in text
    assert 'profiles: ["backup"]' in text
    # Secrets stay in the gitignored .env file, never in Compose.
    assert 'SECRET_KEY:' not in text


def test_dockerignore_excludes_secrets_and_local_state():
    text = (ROOT / '.dockerignore').read_text(encoding='utf-8')
    for entry in ('.env', '.env.*', '*.db', 'uploads/*', 'backups/'):
        assert entry in text
