"""M24 — case lists are bounded, sorted globally and exports are streamed."""
import csv
import io

import sqlalchemy as sa

from datetime import datetime, timedelta

from app import db
from app.models import Case, User


def _case(app, title, *, priority='P3', user_id=None, group_id=None,
          assigned_to_id=None, created_date=None):
    with app.app_context():
        if user_id is None:
            user_id = User.query.filter_by(username='staffadmin').one().id
        case = Case(title=title, description='d', user_id=user_id,
                    case_type='Technical', status='open', priority=priority,
                    created_date=created_date or datetime.utcnow(),
                    assignment_group_id=group_id,
                    assigned_to_id=assigned_to_id)
        db.session.add(case)
        db.session.commit()
        return case.id


def test_all_cases_paginates_and_preserves_filters(staff_client, app,
                                                    monkeypatch):
    monkeypatch.setenv('CASE_PER_PAGE', '2')
    for i in range(5):
        _case(app, f'Paged case {i}')

    page1 = staff_client.get('/cases?q=Paged').get_data(as_text=True)
    assert 'Page 1 of 3' in page1
    assert 'page=2' in page1
    assert 'q=Paged' in page1
    assert sum(f'Paged case {i}' in page1 for i in range(5)) == 2

    page2 = staff_client.get('/cases?q=Paged&page=2').get_data(as_text=True)
    assert 'Page 2 of 3' in page2
    assert 'page=1' in page2 and 'page=3' in page2
    assert sum(f'Paged case {i}' in page2 for i in range(5)) == 2


def test_priority_sort_is_global_across_pages(staff_client, app, monkeypatch):
    monkeypatch.setenv('CASE_PER_PAGE', '2')
    _case(app, 'Old P5', priority='P5')
    _case(app, 'Old P1', priority='P1')
    _case(app, 'New P1', priority='P1')
    _case(app, 'Middle P3', priority='P3')

    page1 = staff_client.get('/cases').get_data(as_text=True)
    assert 'New P1' in page1 and 'Old P1' in page1
    assert 'Middle P3' not in page1 and 'Old P5' not in page1
    page2 = staff_client.get('/cases?page=2').get_data(as_text=True)
    assert 'Middle P3' in page2 and 'Old P5' in page2
    assert 'New P1' not in page2


def test_user_dashboard_paginates(plain_client, app, monkeypatch):
    monkeypatch.setenv('CASE_PER_PAGE', '2')
    with app.app_context():
        user_id = User.query.filter_by(username='plainuser').one().id
    for i in range(3):
        _case(app, f'Mine {i}', user_id=user_id,
              created_date=datetime.utcnow() + timedelta(days=i + 1))

    page1 = plain_client.get('/dashboard').get_data(as_text=True)
    assert 'Page 1 of 2' in page1
    assert 'page=2' in page1
    page2 = plain_client.get('/dashboard?page=2').get_data(as_text=True)
    assert 'Page 2 of 2' in page2
    assert 'Mine 0' in page2
    assert 'Mine 2' not in page2


def test_case_csv_export_is_streamed_with_bom(staff_client, app, monkeypatch):
    monkeypatch.setenv('CASE_PER_PAGE', '1')
    cid = _case(app, 'Streamed export case')
    response = staff_client.get('/export/all')
    body = response.get_data(as_text=True)
    assert body.startswith('\ufeff')
    rows = list(csv.reader(io.StringIO(body.lstrip('\ufeff'))))
    assert rows[0][0] == 'ID'
    assert str(cid) in {row[0] for row in rows[1:]}
    # Pagination size must not truncate CSV exports.
    assert any(row[1] == 'Streamed export case' for row in rows[1:])


def test_case_filter_indexes_exist(app):
    with app.app_context():
        indexes = sa.inspect(db.engine).get_indexes('case')
    columns = {tuple(i['column_names']) for i in indexes}
    assert ('user_id', 'deleted_at') in columns
    assert ('assignment_group_id', 'deleted_at') in columns
    assert ('assigned_to_id', 'deleted_at') in columns
    assert ('priority', 'created_date') in columns
