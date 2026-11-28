"""M7 completion: audit retention (export-before-purge) and login history."""
import os
from datetime import datetime, timedelta


def _seed(app, *, days=30):
    from app import db
    from app.models import AuditLog, OrgSetting

    with app.app_context():
        org = OrgSetting.get()
        org.audit_retention_days = days
        old = datetime.utcnow() - timedelta(days=100)
        recent = datetime.utcnow() - timedelta(days=1)
        db.session.add_all([
            AuditLog(action='old_action', actor_name='seed',
                     details='old-one', timestamp=old),
            AuditLog(action='old_action', actor_name='seed',
                     details='old-two', timestamp=old),
            AuditLog(action='recent_action', actor_name='seed',
                     details='recent-one', timestamp=recent),
        ])
        db.session.commit()


def _archive_files(app):
    return sorted(os.listdir(app.config['AUDIT_EXPORT_DIR']))


def test_retention_preview_counts_only_expired_rows(staff_client, app, tmp_path):
    app.config['AUDIT_EXPORT_DIR'] = str(tmp_path / 'exports')
    _seed(app)
    r = staff_client.get('/admin/audit-log/retention')
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert 'Audit Log Retention' in body
    assert '30 day(s)' in body
    assert 'Export &amp; purge 2 row(s)' in body
    # Preview must not purge or write anything.
    assert _archive_files(app) == []
    with app.app_context():
        from app.models import AuditLog
        assert AuditLog.query.filter_by(details='old-one').count() == 1


def test_purge_exports_before_deleting_and_logs_summary(staff_client, app, tmp_path):
    app.config['AUDIT_EXPORT_DIR'] = str(tmp_path / 'exports')
    _seed(app)
    r = staff_client.post('/admin/audit-log/retention', data={'confirm': '1'},
                          follow_redirects=True)
    assert r.status_code == 200
    assert 'Exported and purged 2 audit row(s)' in r.get_data(as_text=True)

    files = _archive_files(app)
    assert len(files) == 1
    path = os.path.join(app.config['AUDIT_EXPORT_DIR'], files[0])
    with open(path, encoding='utf-8') as handle:
        archive = handle.read()
    assert archive.startswith('\ufeff')
    assert 'old-one' in archive and 'old-two' in archive
    assert 'recent-one' not in archive

    with app.app_context():
        from app.models import AuditLog
        assert AuditLog.query.filter_by(details='old-one').count() == 0
        assert AuditLog.query.filter_by(details='old-two').count() == 0
        assert AuditLog.query.filter_by(details='recent-one').count() == 1
        entry = AuditLog.query.filter_by(action='audit_purge').one()
        assert 'count=2' in entry.details
        assert 'cutoff=' in entry.details
        assert entry.actor_name == 'staffadmin'

    download = staff_client.get(f'/admin/audit-log/exports/{files[0]}')
    assert download.status_code == 200
    assert download.data.startswith(b'\xef\xbb\xbf')
    assert b'old-one' in download.data
    assert staff_client.get('/admin/audit-log/exports/../../etc/passwd').status_code == 404


def test_zero_retention_disables_purge(staff_client, app, tmp_path):
    app.config['AUDIT_EXPORT_DIR'] = str(tmp_path / 'exports')
    _seed(app, days=0)
    r = staff_client.post('/admin/audit-log/retention', data={'confirm': '1'},
                          follow_redirects=True)
    assert 'retention is' in r.get_data(as_text=True).lower()
    with app.app_context():
        from app.models import AuditLog
        assert AuditLog.query.filter_by(details='old-one').count() == 1
    assert _archive_files(app) == []


def test_confirmation_is_required(staff_client, app, tmp_path):
    app.config['AUDIT_EXPORT_DIR'] = str(tmp_path / 'exports')
    _seed(app)
    staff_client.post('/admin/audit-log/retention', follow_redirects=True)
    with app.app_context():
        from app.models import AuditLog
        assert AuditLog.query.filter_by(details='old-one').count() == 1


def test_retention_setting_survives_settings_save(staff_client, app):
    r = staff_client.post('/admin/settings', data={
        'audit_retention_days': '90', 'smtp_use_tls': 'y',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        from app.models import OrgSetting
        assert OrgSetting.get().audit_retention_days == 90

    page = staff_client.get('/admin/settings').get_data(as_text=True)
    assert 'value="90"' in page
    assert '/admin/audit-log/retention' in page


def test_login_history_view_filters_and_exports(staff_client, app):
    from app import db
    from app.models import LoginAttempt

    with app.app_context():
        db.session.add_all([
            LoginAttempt(username='history_alice', ip='198.51.100.11',
                         success=True, timestamp=datetime(2026, 1, 5, 12)),
            LoginAttempt(username='history_bob', ip='198.51.100.12',
                         success=False, timestamp=datetime(2026, 1, 5, 13)),
            LoginAttempt(username='history_alice', ip='198.51.100.11',
                         success=True, timestamp=datetime(2026, 2, 5, 12)),
        ])
        db.session.commit()

    view = staff_client.get('/admin/login-history?username=history_alice')
    body = view.get_data(as_text=True)
    assert view.status_code == 200
    assert 'history_alice' in body
    assert 'history_bob' not in body
    assert 'date_from=2026-01-01' not in body  # no date filter was requested

    dated = staff_client.get(
        '/admin/login-history?date_from=2026-01-01&date_to=2026-01-31')
    assert 'history_alice' in dated.get_data(as_text=True)
    assert '2026-02-05' not in dated.get_data(as_text=True)

    exported = staff_client.get('/admin/login-history/export?result=failure')
    text = exported.get_data(as_text=True)
    assert 'timestamp,username,ip,result' in text
    assert 'history_bob' in text
    assert 'history_alice' not in text


def test_login_history_is_paginated(staff_client, app):
    from app import db
    from app.models import LoginAttempt

    with app.app_context():
        db.session.add_all([
            LoginAttempt(username='pager', ip='192.0.2.1', success=True,
                         timestamp=datetime(2026, 1, 1))
            for _ in range(70)
        ])
        db.session.commit()

    first = staff_client.get('/admin/login-history?username=pager').get_data(as_text=True)
    assert 'Page 1 of' in first
    assert 'page=2' in first
    second = staff_client.get('/admin/login-history?username=pager&page=2').get_data(as_text=True)
    assert 'Page 2 of' in second


def test_audit_admin_pages_are_admin_only(plain_client, app):
    assert plain_client.get('/admin/login-history').status_code == 302
    assert plain_client.get('/admin/login-history/export').status_code == 302
    assert plain_client.get('/admin/audit-log/retention').status_code == 302
