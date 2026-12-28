"""H13 — scheduler ownership belongs to one process, never the web workers.

The app exposes and shuts down its scheduler cleanly but no longer replaces
host signal handlers; ``scheduler_worker.py`` owns those in the one dedicated
scheduler process. ``SCHEDULER_ENABLED=0`` must skip scheduler startup entirely.
"""
import signal


def _seed_env(monkeypatch, tmp_path, name='q3.db'):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path}/{name}')
    monkeypatch.setenv('SECRET_KEY', 'b' * 40)
    monkeypatch.setenv('ADMIN_CREATE', 'false')
    monkeypatch.setenv('SCHEDULER_ENABLED', '1')


def test_scheduler_is_exposed_and_leaves_signals_alone(monkeypatch, tmp_path):
    from app import create_app

    _seed_env(monkeypatch, tmp_path)
    prev_term = signal.getsignal(signal.SIGTERM)
    prev_int = signal.getsignal(signal.SIGINT)
    app = create_app(testing=False)
    try:
        scheduler = getattr(app, 'scheduler', None)
        assert scheduler is not None
        assert signal.getsignal(signal.SIGTERM) == prev_term
        assert signal.getsignal(signal.SIGINT) == prev_int
        assert {job.id for job in scheduler.get_jobs()} == {
            'ola_sla_updater', 'case_retention_purge', 'audit_retention_purge',
            'scheduled_reports'}
        scheduler.shutdown(wait=False)
        assert not scheduler.running
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)


def test_scheduler_can_be_disabled_for_web_workers(monkeypatch, tmp_path):
    from app import create_app

    _seed_env(monkeypatch, tmp_path, 'worker.db')
    monkeypatch.setenv('SCHEDULER_ENABLED', '0')
    prev_term = signal.getsignal(signal.SIGTERM)
    app = create_app(testing=False)
    assert getattr(app, 'scheduler', None) is None
    assert signal.getsignal(signal.SIGTERM) == prev_term
