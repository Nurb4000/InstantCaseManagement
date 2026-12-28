"""M7: retain audit history for a bounded period, exporting before purge.

The service is shared by the admin's preview/purge screen and the scheduled
job, so neither path can forget the export step. The CSV export uses the same
formula-safe/BOM writer as the downloadable audit log.
"""
import os
from datetime import datetime, timedelta

from app import db
from app.audit import log_audit, system_actor
from app.csv_utils import csv_text
from app.models import AuditLog, OrgSetting

DEFAULT_RETENTION_DAYS = 365
EXPORT_FOLDER = 'audit_exports'


def retention_days():
    """Configured retention window; 0 means the policy is disabled."""
    setting = OrgSetting.get()
    value = getattr(setting, 'audit_retention_days', DEFAULT_RETENTION_DAYS)
    if value is None:
        return DEFAULT_RETENTION_DAYS
    return max(0, int(value))


def cutoff_for(days, now=None):
    return (now or datetime.utcnow()) - timedelta(days=days)


def eligible_logs(cutoff):
    """Audit rows older than ``cutoff``, oldest first."""
    return (AuditLog.query.filter(AuditLog.timestamp < cutoff)
            .order_by(AuditLog.timestamp.asc(), AuditLog.id.asc()))


def _rows(logs):
    rows = [['timestamp', 'action', 'actor', 'target_type', 'target_id', 'details']]
    for log in logs:
        ts = log.timestamp.strftime('%Y-%m-%d %H:%M:%S') if log.timestamp else ''
        rows.append([ts, log.action, log.actor_name or '', log.target_type or '',
                     log.target_id or '', log.details or ''])
    return rows


def export_dir(app=None):
    """Directory for archive CSVs (overridable with ``AUDIT_EXPORT_DIR``)."""
    from flask import current_app

    application = app or current_app._get_current_object()
    path = (application.config.get('AUDIT_EXPORT_DIR') or
            os.path.join(application.instance_path, EXPORT_FOLDER))
    os.makedirs(path, exist_ok=True)
    return path


def export_logs(logs, app=None):
    """Write an archive CSV, returning its full path."""
    filename = ('audit_export_'
                + datetime.utcnow().strftime('%Y%m%d_%H%M%S%f') + '.csv')
    path = os.path.join(export_dir(app), filename)
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        handle.write(csv_text(_rows(logs)))
    return path


def purge_old_logs(*, days=None, actor_name=None, app=None):
    """Export and then delete expired audit rows.

    Returns ``(count, export_path)``. The delete is committed before the
    summary is audited, so a failing audit write cannot roll it back; the
    archive is always written first.
    """
    days = retention_days() if days is None else max(0, int(days))
    if days <= 0:
        return 0, None
    cutoff = cutoff_for(days)
    logs = eligible_logs(cutoff).all()
    if not logs:
        return 0, None

    path = export_logs(logs, app)
    ids = [log.id for log in logs]
    AuditLog.query.filter(AuditLog.id.in_(ids)).delete(synchronize_session=False)
    db.session.commit()

    actor = system_actor(actor_name) if actor_name else None
    log_audit('audit_purge', target_type='AuditLog',
              details=(f'cutoff={cutoff.strftime("%Y-%m-%d %H:%M:%S")} '
                       f'count={len(ids)} export={os.path.basename(path)}'),
              user=actor)
    return len(ids), path
