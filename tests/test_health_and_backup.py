"""M21/M22: SQLite pragmas, health endpoint, request IDs and backup script."""
import os
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path


# ---------------------------------------------------------------------------
# M21 — SQLite connection hardening
# ---------------------------------------------------------------------------

def test_sqlite_connections_enable_pragmas(app):
    from sqlalchemy import text

    assert app.config['SQLALCHEMY_ENGINE_OPTIONS']['connect_args']['timeout'] == 30
    with app.app_context():
        from app import db as sql_db

        with sql_db.engine.connect() as connection:
            assert connection.execute(text('PRAGMA foreign_keys')).scalar() == 1
            assert connection.execute(text('PRAGMA busy_timeout')).scalar() == 30000
            assert connection.execute(text('PRAGMA journal_mode')).scalar() == 'wal'


def test_foreign_keys_are_enforced(app):
    from sqlalchemy.exc import IntegrityError

    from app import db as sql_db
    from app.models import AuditLog

    with app.app_context():
        sql_db.session.add(AuditLog(action='bad_fk_test', actor_user_id=999999))
        try:
            sql_db.session.commit()
        except IntegrityError:
            sql_db.session.rollback()
        else:
            raise AssertionError('foreign_keys=ON was not applied')


# ---------------------------------------------------------------------------
# M22 — health check, request IDs, backup script
# ---------------------------------------------------------------------------

def test_health_endpoint_reports_database_status(client):
    response = client.get('/health')
    assert response.status_code == 200
    body = response.get_json()
    assert body['status'] == 'ok'
    assert body['database'] == 'ok'
    assert body['request_id']
    assert body['timestamp'].endswith('Z')


def test_health_reports_database_failure(monkeypatch, client):
    import app.routes.health as health

    def fail():
        raise RuntimeError('database unavailable')

    monkeypatch.setattr(health, 'check_database', fail)
    response = client.get('/health')
    assert response.status_code == 503
    assert response.get_json()['status'] == 'error'
    assert response.get_json()['database'] == 'unavailable'


def test_request_ids_are_generated_and_echoed(client):
    generated = client.get('/health')
    assert len(generated.headers['X-Request-ID']) == 32

    supplied = client.get('/health', headers={'X-Request-ID': 'trace-123'})
    assert supplied.headers['X-Request-ID'] == 'trace-123'
    assert supplied.get_json()['request_id'] == 'trace-123'

    other = client.get('/')
    assert other.headers.get('X-Request-ID')


def test_backup_script_snapshots_db_and_uploads(tmp_path):
    root = Path(__file__).resolve().parents[1]
    db_path = tmp_path / 'app.db'
    with sqlite3.connect(db_path) as connection:
        connection.execute('CREATE TABLE marker (value INTEGER)')
        connection.execute('INSERT INTO marker VALUES (42)')

    uploads = tmp_path / 'uploads'
    uploads.mkdir()
    (uploads / 'note.txt').write_text('attachment', encoding='utf-8')
    backup_dir = tmp_path / 'backups'

    env = dict(os.environ, DB_PATH=str(db_path), UPLOAD_FOLDER=str(uploads),
               BACKUP_DIR=str(backup_dir))
    result = subprocess.run([sys.executable, str(root / 'scripts' / 'backup.py')],
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

    snapshots = list(backup_dir.glob('instant_call_center_*.db'))
    assert len(snapshots) == 1
    with sqlite3.connect(snapshots[0]) as connection:
        assert connection.execute('SELECT value FROM marker').fetchone()[0] == 42

    archives = list(backup_dir.glob('uploads_*.tar.gz'))
    assert len(archives) == 1
    with tarfile.open(archives[0]) as archive:
        member = archive.extractfile('uploads/note.txt')
        assert member is not None and member.read() == b'attachment'
