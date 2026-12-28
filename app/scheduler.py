import csv
import io
import logging
from datetime import datetime

logger = logging.getLogger(__name__)


def run_ola_sla_update(app):
    """Background job: update OLA/SLA for all active cases."""
    with app.app_context():
        from app import db
        from app.models import Case
        from app.ola import update_ola, get_ola_elapsed
        from app.sla import update_sla, get_sla_pct

        now = datetime.utcnow()
        cases = Case.query.filter(
            Case.status != 'resolved',
            Case.deleted_at.is_(None),
            Case.ola_started_at.isnot(None) | Case.sla_started_at.isnot(None)
        ).all()

        count = 0
        for case in cases:
            try:
                if case.ola_started_at is not None:
                    update_ola(case)
                if case.sla_started_at is not None:
                    update_sla(case)
                count += 1
            except Exception:
                logger.exception(f'Error updating OLA/SLA for case {case.id}')

        db.session.commit()
        logger.info(f'OLASLA update: checked {len(cases)} cases ({count} processed), {now}')


def _report_due(report, now):
    last = report.last_sent_at
    if last is None:
        return True
    if report.frequency == 'monthly':
        return (last.year, last.month) != (now.year, now.month)
    if report.frequency == 'weekly':
        return last.isocalendar()[:2] != now.isocalendar()[:2]
    return last.date() != now.date()


def send_scheduled_report(report, force=False, now=None):
    """Build the CSV for one scheduled report and email it."""
    from urllib.parse import parse_qs
    from app import db
    from app.models import Case
    from app.email import send_email_result
    now = now or datetime.utcnow()
    if not force and not _report_due(report, now):
        return False
    query = Case.query.filter(Case.deleted_at.is_(None))
    params = parse_qs(report.filters or '', keep_blank_values=False)
    status = (params.get('status') or [''])[0].strip()
    if status:
        query = query.filter(Case.status == status)
    priority = (params.get('priority') or [''])[0].strip().upper()
    if priority:
        query = query.filter(Case.priority == priority)
    cases = query.order_by(Case.created_date.desc()).limit(5000).all()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['id', 'title', 'status', 'priority', 'case_type',
                     'category', 'group', 'assignee', 'created', 'resolved'])
    for case in cases:
        writer.writerow([
            case.id, case.title, case.status, case.priority or '',
            case.case_type or '', case.category or '',
            case.assignment_group.name if case.assignment_group else '',
            case.assigned_to.username if case.assigned_to else '',
            case.created_date.isoformat() if case.created_date else '',
            case.resolved_date.isoformat() if case.resolved_date else '',
        ])
    csv_body = out.getvalue()
    delivered, status_text = send_email_result(
        report.recipient, f'Scheduled case report: {report.name}',
        f'Attached is the scheduled report "{report.name}" ({len(cases)} cases).',
        attachments=[(f'{report.name}.csv', csv_body, 'text/csv')])
    if delivered:
        report.last_sent_at = now
        db.session.commit()
    logger.info('Scheduled report %s send status=%s', report.id, status_text)
    return delivered


def run_scheduled_reports(app):
    """Hourly job: send every enabled scheduled report that is due."""
    with app.app_context():
        from app import db
        from app.models import ScheduledReport
        for report in ScheduledReport.query.filter_by(enabled=True).all():
            try:
                send_scheduled_report(report)
            except Exception:
                db.session.rollback()
                logger.exception('Scheduled report %s failed', report.id)
