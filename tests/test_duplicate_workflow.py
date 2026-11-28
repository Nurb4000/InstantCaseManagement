"""M2: duplicate overrides, staff review/merge and CSV dry-run reporting."""
import base64
import csv
import io
from datetime import datetime, timedelta

from app import db
from app.models import (Attachment, AuditLog, Case, CaseCategory, CaseType,
                        Comment, Notification, OLAEvent, SLAEvent)


def _seed(app):
    with app.app_context():
        if not CaseType.query.filter_by(name='Technical').first():
            db.session.add(CaseType(name='Technical', sort_order=0, sla_hours=48))
        if not CaseCategory.query.filter_by(name='Software').first():
            db.session.add(CaseCategory(name='Software', sort_order=0))
        db.session.commit()


def _case(app, title, description, **extra):
    from app.models import User
    with app.app_context():
        user = (User.query.filter_by(username='staffadmin').first() or
                User.query.first())
        values = dict(title=title, description=description, user_id=user.id,
                      case_type='Technical', category='Software', status='open')
        values.update(extra)
        case = Case(**values)
        db.session.add(case)
        db.session.commit()
        return case.id


def _submit(client, title, description, **extra):
    data = {'title': title, 'description': description,
            'case_type': 'Technical', 'category': 'Software',
            'submitted_for': 'Acme'}
    data.update(extra)
    return client.post('/submit_case', data=data, follow_redirects=True)


def _upload(rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return io.BytesIO(out.getvalue().encode('utf-8'))


def _csv_text(rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue()


def test_override_requires_reason_and_links_case(staff_client, app):
    _seed(app)
    original = _case(app, 'Elevator stuck between floors',
                     'Elevator stopped between floor two and three.')
    no_reason = _submit(staff_client, 'Elevator stuck between floors',
                        'Elevator stopped between floor two and three.',
                        confirm_duplicate='1', duplicate_reason='  ')
    assert no_reason.status_code == 200
    assert b'reason is required' in no_reason.data.lower()

    r = _submit(staff_client, 'Elevator stuck between floors',
                'Elevator stopped between floor two and three.',
                confirm_duplicate='1',
                duplicate_reason='New occurrence after the repair')
    assert r.status_code == 200
    with app.app_context():
        override = Case.query.filter_by(
            title='Elevator stuck between floors').order_by(Case.id.desc()).first()
        assert override.id != original
        assert override.duplicate_of_id == original
        audit = AuditLog.query.filter_by(
            action='duplicate_override', target_id=override.id).one()
        assert 'New occurrence after the repair' in audit.details
        assert override.duplicate_of.id == original
        assert Case.query.get(original).duplicates[0].id == override.id

    queue = staff_client.get('/admin/cases/duplicates')
    assert queue.status_code == 200
    assert b'Duplicate Review' in queue.data
    assert b'New occurrence after the repair' in queue.data


def test_description_similarity_still_detected_with_different_title(staff_client, app):
    _seed(app)
    description = 'Accounting export fails with zebraquantum ledger error'
    _case(app, 'Untitled complaint', description)
    r = _submit(staff_client, 'A different subject line', description)
    assert r.status_code == 200
    assert b'already exists' in r.data.lower()
    with app.app_context():
        assert Case.query.filter_by(title='A different subject line').count() == 0


def test_candidates_outside_lookback_are_not_blocked(staff_client, app, monkeypatch):
    from app.routes import cases as cases_route
    _seed(app)
    monkeypatch.setattr(cases_route, '_F6_LOOKBACK_DAYS', 10)
    _case(app, 'Old annual report issue', 'The old annual report is incorrect.',
          created_date=datetime.utcnow() - timedelta(days=100))
    r = _submit(staff_client, 'Old annual report issue',
                'The old annual report is incorrect.')
    assert r.status_code == 200
    with app.app_context():
        rows = Case.query.filter_by(title='Old annual report issue').all()
        assert len(rows) == 2  # old case + the freshly submitted one
        assert max(rows, key=lambda c: c.id).duplicate_of_id is None


def test_merge_moves_history_and_soft_deletes_duplicate(staff_client, app):
    _seed(app)
    primary = _case(app, 'Primary outage', 'The shared outage report.')
    duplicate = _case(app, 'Duplicate outage', 'The shared outage report.')
    third = _case(app, 'Third outage', 'Another recurrence.')
    with app.app_context():
        dup = Case.query.get(duplicate)
        dup.duplicate_of_id = primary
        third_row = Case.query.get(third)
        third_row.duplicate_of_id = duplicate
        db.session.add(Comment(content='Merged note', user_id=dup.user_id,
                               case_id=duplicate))
        db.session.add(Attachment(filename='log.txt', filepath='/tmp/log.txt',
                                  case_id=duplicate))
        db.session.add(SLAEvent(case_id=duplicate, event_type='sla_started'))
        db.session.add(OLAEvent(case_id=duplicate, event_type='ola_started'))
        db.session.commit()

    r = staff_client.post(f'/case/{primary}/merge', data={
        'duplicate_id': str(duplicate), 'merge_reason': 'Same underlying fault',
    }, follow_redirects=True)
    assert r.status_code == 200
    assert b'merged into' in r.data.lower()

    with app.app_context():
        assert Case.query.get(duplicate).deleted_at is not None
        assert Case.query.get(duplicate).duplicate_of_id == primary
        assert Case.query.get(third).duplicate_of_id == primary
        assert Comment.query.filter_by(case_id=primary).filter_by(
            content='Merged note').count() == 1
        assert Attachment.query.filter_by(case_id=primary).count() == 1
        assert SLAEvent.query.filter_by(case_id=primary).count() == 1
        assert OLAEvent.query.filter_by(case_id=primary).count() == 1
        assert Notification.query.filter_by(case_id=primary,
                                            event_type='merged').count() == 1
        assert AuditLog.query.filter_by(action='case_merge',
                                        target_id=primary).count() == 1
        assert Case.query.get(primary).deleted_at is None


def test_merge_requires_reason(staff_client, app):
    _seed(app)
    primary = _case(app, 'Primary case', 'Primary description.')
    duplicate = _case(app, 'Other case', 'Other description.')
    r = staff_client.post(f'/case/{primary}/merge', data={
        'duplicate_id': str(duplicate), 'merge_reason': ' ',
    }, follow_redirects=True)
    assert r.status_code == 200
    assert b'reason is required' in r.data.lower()
    with app.app_context():
        assert Case.query.get(duplicate).deleted_at is None


def test_non_staff_cannot_use_review_or_merge(plain_client, app):
    _seed(app)
    primary = _case(app, 'Restricted primary', 'Primary description.')
    duplicate = _case(app, 'Restricted duplicate', 'Other description.')
    assert plain_client.get('/admin/cases/duplicates').status_code == 302
    r = plain_client.post(f'/case/{primary}/merge', data={
        'duplicate_id': str(duplicate), 'merge_reason': 'not allowed',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Case.query.get(duplicate).deleted_at is None


def test_import_preview_is_a_dry_run_and_confirm_applies_it(staff_client, app):
    rows = [
        ['Title', 'Description', 'Submitted By', 'Type', 'Category'],
        ['CSV duplicate case', 'Original CSV description.', 'staffadmin',
         'Technical', 'Software'],
    ]
    _case(app, 'CSV duplicate case', 'Original CSV description.')
    preview = staff_client.post('/admin/cases/import',
                                data={'file': (_upload(rows), 'preview.csv'),
                                      'preview': '1'},
                                content_type='multipart/form-data')
    assert preview.status_code == 200
    assert b'Dry run only' in preview.data
    assert b'Skip' in preview.data
    assert b'Confirm import' in preview.data
    with app.app_context():
        assert Case.query.filter_by(title='CSV duplicate case').count() == 1

    fresh_rows = [
        ['Title', 'Description', 'Submitted By', 'Type', 'Category'],
        ['CSV fresh case', 'A completely new CSV description.', 'staffadmin',
         'Technical', 'Software'],
    ]
    encoded = base64.b64encode(_csv_text(fresh_rows).encode()).decode()
    r = staff_client.post('/admin/cases/import', data={
        'confirm_import': '1', 'import_text': encoded,
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Case.query.filter_by(title='CSV fresh case').count() == 1


def test_normal_import_reports_skipped_duplicates(staff_client, app):
    rows = [
        ['Title', 'Description', 'Submitted By', 'Type', 'Category'],
        ['Reported duplicate', 'Description that repeats exactly.', 'staffadmin',
         'Technical', 'Software'],
        ['Reported duplicate', 'Description that repeats exactly.', 'staffadmin',
         'Technical', 'Software'],
    ]
    r = staff_client.post('/admin/cases/import',
                          data={'file': (_upload(rows), 'import.csv')},
                          content_type='multipart/form-data',
                          follow_redirects=True)
    assert r.status_code == 200
    assert b'skipped 1' in r.data.lower()
    assert b'line 3' in r.data.lower()
    with app.app_context():
        assert Case.query.filter_by(title='Reported duplicate').count() == 1
