"""Regression tests for H12 (weak example secret), L2 (case API) and L9 (CSV)."""
import csv
import io

from app import _is_weak_secret, db
from app.models import AuditLog, Case, User


def test_shipped_example_secret_is_rejected():
    assert _is_weak_secret('SET-A-LONG-RANDOM-SECRET-KEY-HERE')
    assert _is_weak_secret('please-change-this-before-deploying-1234')
    assert not _is_weak_secret('a' * 12 + 'B7!x9' + 'c' * 20)


def test_csv_export_neutralises_formula_injection(app, plain_client):
    with app.app_context():
        user = User.query.filter_by(username='plainuser').first()
        db.session.add(Case(
            title='=HYPERLINK("http://evil.example","click")',
            description='+SUM(A1:A9)', user_id=user.id, status='open'))
        db.session.commit()

    response = plain_client.get('/export/user')
    assert response.status_code == 200
    assert response.get_data(as_text=True).startswith('\ufeff')
    rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))
    assert rows[1][1].startswith("'=HYPERLINK")
    assert rows[1][2].startswith("'+SUM")


def test_api_cases_is_paginated_and_filtered(plain_client, app):
    with app.app_context():
        user = User.query.filter_by(username='plainuser').first()
        for i in range(3):
            db.session.add(Case(title=f'Widget {i}', description='normal',
                                user_id=user.id, status='open'))
        db.session.add(Case(title='Urgent leak', description='other',
                            user_id=user.id, status='resolved'))
        db.session.commit()

    response = plain_client.get('/api/cases?per_page=2&page=1')
    assert response.status_code == 200
    payload = response.get_json()
    assert payload['total'] == 4
    assert payload['pages'] == 2
    assert len(payload['cases']) == 2
    assert 'priority' in payload['cases'][0]

    filtered = plain_client.get('/api/cases?q=widget').get_json()
    assert filtered['total'] == 3
    assert all('widget' in c['title'].lower() for c in filtered['cases'])

    status = plain_client.get('/api/cases?status=resolved').get_json()
    assert status['total'] == 1

    second = plain_client.get('/api/cases?per_page=2&page=2').get_json()
    assert len(second['cases']) == 2
    assert {c['id'] for c in second['cases']}.isdisjoint(
        {c['id'] for c in payload['cases']})


def test_audit_csv_honours_actor_filter(staff_client, app):
    with app.app_context():
        db.session.add_all([
            AuditLog(action='user_create', actor_name='alice', details='one'),
            AuditLog(action='user_create', actor_name='bob', details='two'),
        ])
        db.session.commit()

    body = staff_client.get('/admin/audit-log/export?actor=alice').get_data(as_text=True)
    assert 'alice' in body
    assert 'bob' not in body
