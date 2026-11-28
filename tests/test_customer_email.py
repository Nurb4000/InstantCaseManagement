"""L4 — on-behalf cases notify a validated customer address, not a display name."""
import csv
import io

from app import db
from app.models import Case, EmailLog


def _submit(client, app, title, email, name='Acme Requester'):
    response = client.post('/submit_case', data={
        'title': title, 'description': 'Please help',
        'case_type': 'Technical', 'category': 'Software',
        'submitted_for': name, 'submitted_for_email': email,
    }, follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        return Case.query.filter_by(title=title).one()


def test_submitted_for_email_used_as_recipient(staff_client, app):
    case = _submit(staff_client, app, 'On behalf case',
                   'customer@example.com')
    assert case.submitted_for == 'Acme Requester'
    assert case.customer_email == 'customer@example.com'

    staff_client.post(f'/case/{case.id}/email-customer', data={
        'subject': 'Update', 'body': 'We are working on it',
    }, follow_redirects=True)
    with app.app_context():
        log = EmailLog.query.order_by(EmailLog.id.desc()).first()
        assert log.recipient == 'customer@example.com'


def test_invalid_submitted_for_email_is_rejected(staff_client, app):
    body = staff_client.post('/submit_case', data={
        'title': 'Bad recipient', 'description': 'Please help',
        'case_type': 'Technical', 'category': 'Software',
        'submitted_for': 'Acme', 'submitted_for_email': 'not-an-email',
    }, follow_redirects=True).get_data(as_text=True)
    assert 'valid email' in body.lower() or 'invalid' in body.lower()
    with app.app_context():
        assert Case.query.filter_by(title='Bad recipient').first() is None


def test_legacy_free_text_email_fallback(staff_client, app):
    with app.app_context():
        from app.models import User
        user = User.query.first()
        case = Case(title='Legacy recipient', description='d', user_id=user.id,
                    submitted_for='old@example.com')
        db.session.add(case)
        db.session.commit()
        assert case.customer_email == 'old@example.com'


def test_csv_export_import_round_trips_customer_email(staff_client, app):
    case = _submit(staff_client, app, 'CSV customer email',
                   'roundtrip@example.com')
    body = staff_client.get('/export/all').get_data(as_text=True).lstrip('\ufeff')
    rows = {row['Title']: row for row in csv.DictReader(io.StringIO(body))}
    assert rows['CSV customer email']['Submitted For Email'] == 'roundtrip@example.com'
    assert rows['CSV customer email']['Submitted For'] == 'Acme Requester'
