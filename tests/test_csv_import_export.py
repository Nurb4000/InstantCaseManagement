"""M5 — export-faithful CSV import, preview validation and atomic batches."""
import base64
import csv
import io
from datetime import datetime


HEADER = ['ID', 'Title', 'Description', 'Submitted By', 'Submitted For',
          'Submitted For Email', 'Assigned To', 'Group', 'State', 'Status', 'Type', 'Category',
          'Created', 'Resolved', 'Priority', 'SLA Status',
          'SLA Remaining (h)', 'SLA Paused (s)', 'OLA Status',
          'OLA Remaining (h)', 'Inventory Item']


def _csv_bytes(rows):
    out = io.StringIO()
    writer = csv.writer(out)
    for row in rows:
        writer.writerow(row)
    return io.BytesIO(out.getvalue().encode('utf-8'))


def _upload(client, rows, extra=None):
    data = {'file': (_csv_bytes(rows), 'cases.csv')}
    data.update(extra or {})
    return client.post('/admin/cases/import', data=data,
                       content_type='multipart/form-data')


def _export_rows(client):
    response = client.get('/export/all?resolved=1')
    assert response.status_code == 200
    return list(csv.DictReader(io.StringIO(
        response.get_data(as_text=True).lstrip('\ufeff'))))


def _make_case(app, **kwargs):
    from app import db
    from app.models import Case, User

    with app.app_context():
        submitter = User.query.filter_by(username='staffadmin').one()
        triage = kwargs.pop('group', None)
        values = dict(title='CSV Fixture', description='original description',
                      user_id=submitter.id, status='open',
                      case_type='Technical', category='Software')
        values.update(kwargs)
        if triage is not None:
            values['assignment_group_id'] = triage.id
        case = Case(**values)
        db.session.add(case)
        db.session.commit()
        return case.id


def test_import_template_matches_export_columns(staff_client):
    response = staff_client.get('/admin/cases/import/template')
    assert response.status_code == 200
    assert 'attachment; filename=case_import_template.csv' in response.headers['Content-Disposition']
    rows = list(csv.reader(io.StringIO(
        response.get_data(as_text=True).lstrip('\ufeff'))))
    assert rows[0] == HEADER
    assert len(rows) == 2
    assert rows[1][1] == 'Example case'


def test_export_round_trip_preserves_resolved_metadata(staff_client, app):
    from app import db
    from app.models import Case, Group

    with app.app_context():
        group = Group.query.filter_by(name='Triage').one()
    created = datetime(2026, 1, 15, 9, 30, 12, 345678)
    resolved = datetime(2026, 1, 16, 10, 5, 6, 123456)
    cid = _make_case(app, title='Round Trip Case', group=group,
                     status='resolved', submitted_for='customer@example.com',
                     priority='P2', sla_status='sla_red',
                     ola_status='ola_green', sla_total_paused_seconds=3600,
                     created_date=created, resolved_date=resolved)

    exported = next(row for row in _export_rows(staff_client)
                    if row['Title'] == 'Round Trip Case')
    assert exported['Submitted For'] == 'customer@example.com'
    assert exported['Priority'] == 'P2'
    # Remove the original so duplicate detection does not skip the round trip.
    with app.app_context():
        db.session.delete(Case.query.get(cid))
        db.session.commit()

    response = _upload(staff_client, [HEADER, [exported[name] for name in HEADER]])
    assert response.status_code == 302
    with app.app_context():
        imported = Case.query.filter_by(title='Round Trip Case').one()
        assert imported.submitted_for == 'customer@example.com'
        assert imported.priority == 'P2'
        assert imported.status == 'resolved'
        assert imported.sla_status == 'sla_red'
        assert imported.ola_status == 'ola_green'
        assert imported.sla_total_paused_seconds == 3600
        assert imported.created_date == created
        assert imported.resolved_date == resolved
        assert imported.sla_started_at is None
        assert imported.ola_started_at is None


def test_export_round_trip_restores_open_timers(staff_client, app):
    from app import db
    from app.models import Case, Group

    with app.app_context():
        group = Group.query.filter_by(name='Triage').one()
    created = datetime(2026, 2, 3, 8, 0, 0)
    cid = _make_case(app, title='Timer Round Trip', group=group,
                     sla_status='sla_amber', ola_status='ola_amber',
                     sla_total_paused_seconds=1800, created_date=created)

    exported = next(row for row in _export_rows(staff_client)
                    if row['Title'] == 'Timer Round Trip')
    with app.app_context():
        db.session.delete(Case.query.get(cid))
        db.session.commit()

    _upload(staff_client, [HEADER, [exported[name] for name in HEADER]])
    with app.app_context():
        imported = Case.query.filter_by(title='Timer Round Trip').one()
        assert imported.sla_status == 'sla_amber'
        assert imported.ola_status == 'ola_amber'
        assert imported.sla_total_paused_seconds == 1800
        assert imported.sla_started_at == created
        assert imported.ola_started_at == created
        assert imported.sla_target_hours_snapshot is not None
        assert imported.ola_target_hours_snapshot is not None


def test_preview_reports_all_validation_errors_and_can_export_them(staff_client, app):
    from app.models import Case

    rows = [
        ['Title', 'Description', 'Submitted By', 'Status', 'Priority', 'Created'],
        ['Bad Status', 'd', 'staffadmin', 'closed', 'P2', ''],
        ['Bad Date', 'd', 'staffadmin', 'open', 'P2', 'yesterday'],
        ['Bad Priority', 'd', 'staffadmin', 'open', 'P9', ''],
        ['Good', 'd', 'staffadmin', 'in progress', 'p4', '2026-03-04 05:06:07'],
    ]
    text = _csv_bytes(rows).getvalue().decode('utf-8')
    preview = _upload(staff_client, rows, {'preview': '1'})
    body = preview.get_data(as_text=True)
    assert preview.status_code == 200
    assert 'CSV Import Preview' in body
    assert '1 row(s) will be' in body
    assert 'closed' in body and 'is not one of' in body
    assert 'yesterday' in body and 'is not a valid date' in body
    assert 'P9' in body and 'must be P1' in body
    with app.app_context():
        assert Case.query.filter_by(title='Good').first() is None

    errors = staff_client.post('/admin/cases/import/errors', data={
        'import_text': base64.b64encode(text.encode()).decode(),
    })
    assert errors.status_code == 200
    report = list(csv.DictReader(io.StringIO(
        errors.get_data(as_text=True).lstrip('\ufeff'))))
    assert len(report) == 4
    assert report[0]['Result'] == 'skip'
    assert 'closed' in report[0]['Details']
    assert report[-1]['Result'] == 'create'


def test_import_batch_rolls_back_on_failure(staff_client, app, monkeypatch):
    from app import db
    from app.models import Case, CaseType
    from app.routes import cases as cases_routes

    original = cases_routes._resolve_or_create_type
    calls = {'count': 0}

    def flaky(name):
        calls['count'] += 1
        if calls['count'] == 2:
            raise RuntimeError('simulated batch failure')
        return original(name)

    monkeypatch.setattr(cases_routes, '_resolve_or_create_type', flaky)
    rows = [
        ['Title', 'Description', 'Submitted By', 'Type'],
        ['Atomic One', 'first distinct description', 'staffadmin', 'Never Seen Type'],
        ['Atomic Two', 'second distinct description', 'staffadmin', 'Never Seen Type'],
    ]
    response = _upload(staff_client, rows, {'preview': '1'})
    confirm = staff_client.post('/admin/cases/import', data={
        'confirm_import': '1',
        'import_text': base64.b64encode(
            _csv_bytes(rows).getvalue()).decode('utf-8'),
    }, follow_redirects=True)
    body = confirm.get_data(as_text=True)
    assert response.status_code == 200
    assert 'Import failed and was rolled back' in body
    with app.app_context():
        assert Case.query.filter_by(title='Atomic One').first() is None
        assert Case.query.filter_by(title='Atomic Two').first() is None
        assert CaseType.query.filter_by(name='Never Seen Type').first() is None


def test_invalid_date_and_priority_are_skipped_on_direct_import(staff_client, app):
    from app.models import Case

    rows = [
        ['Title', 'Description', 'Submitted By', 'Status', 'Priority', 'Created'],
        ['Invalid Row', 'd', 'staffadmin', 'open', 'P7', 'nope'],
        ['Valid Row', 'd', 'staffadmin', 'open', 'P1', '2026-05-06'],
    ]
    response = _upload(staff_client, rows)
    assert response.status_code == 302
    with app.app_context():
        assert Case.query.filter_by(title='Invalid Row').first() is None
        valid = Case.query.filter_by(title='Valid Row').one()
        assert valid.priority == 'P1'
        assert valid.created_date == datetime(2026, 5, 6)
