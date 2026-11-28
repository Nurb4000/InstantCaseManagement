"""H13/M23: release-step controls and production fail-closed configuration."""
import pytest


def test_db_init_can_be_skipped_for_web_workers(monkeypatch, tmp_path):
    from app import create_app

    db_path = tmp_path / 'no_auto_init.db'
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{db_path}')
    monkeypatch.setenv('SECRET_KEY', 'c' * 40)
    monkeypatch.setenv('ADMIN_CREATE', 'false')
    monkeypatch.setenv('INIT_DB_ON_START', '0')
    monkeypatch.setenv('SCHEDULER_ENABLED', '0')

    application = create_app(testing=True)
    assert getattr(application, 'scheduler', None) is None
    # No connection was made, so the release step still owns schema creation.
    assert not db_path.exists()


def test_seed_cli_command_is_idempotent(app):
    runner = app.test_cli_runner()
    for _ in range(2):
        result = runner.invoke(args=['seed'])
        assert result.exit_code == 0, result.output
    with app.app_context():
        from app.models import CaseState, CaseType, CaseCategory

        assert CaseState.query.count() >= 6
        assert CaseType.query.count() >= 5
        assert CaseCategory.query.count() >= 6


def test_missing_secret_key_fails_closed_outside_tests(monkeypatch):
    from app import create_app

    monkeypatch.delenv('SECRET_KEY', raising=False)
    monkeypatch.delenv('SECRET_KEY_ALLOW_WEAK', raising=False)
    with pytest.raises(RuntimeError, match='SECRET_KEY'):
        create_app(testing=False)
