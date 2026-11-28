"""M9: one set of triage filters/columns across lists and CSV exports."""
import csv
import io

from app import db
from app.models import Case, CaseState, Group, User


def _case(app, title, *, priority='P3', state_id=None, group_id=None,
          assigned_to_id=None, user_id=None, **extra):
    with app.app_context():
        if user_id is None:
            user_id = User.query.filter_by(username='staffadmin').one().id
        case = Case(title=title, description='d', user_id=user_id,
                    case_type='Technical', status='open', priority=priority,
                    state_id=state_id, assignment_group_id=group_id,
                    assigned_to_id=assigned_to_id, **extra)
        db.session.add(case)
        db.session.commit()
        return case.id


def _group_id(app, name='Triage'):
    with app.app_context():
        group = Group.query.filter_by(name=name).first()
        if group is None:
            group = Group(name=name)
            db.session.add(group)
            db.session.commit()
        return group.id


def test_csv_has_triage_columns_and_values(staff_client, app):
    cid = _case(app, 'CSV triage case', priority='P1',
                sla_status='green', ola_status='yellow',
                sla_total_paused_seconds=120)
    r = staff_client.get('/export/all')
    assert r.status_code == 200
    rows = list(csv.reader(io.StringIO(r.get_data(as_text=True))))
    header = rows[0]
    assert header[14:] == ['Priority', 'SLA Status', 'SLA Remaining (h)',
                           'SLA Paused (s)', 'OLA Status',
                           'OLA Remaining (h)', 'Inventory Item']
    row = next(row for row in rows[1:] if row[0] == str(cid))
    assert row[14] == 'P1'
    assert row[15] == 'green'
    assert row[17] == '120'
    assert row[18] == 'yellow'


def test_priority_and_state_filters_match_list_and_export(staff_client, app):
    with app.app_context():
        state = CaseState.query.filter_by(name='Closed').first()
        if state is None:
            state = CaseState(name='Closed', sort_order=99)
            db.session.add(state)
            db.session.commit()
        state_id = state.id

    p1_id = _case(app, 'P1 triage case', priority='P1', state_id=state_id)
    p5_id = _case(app, 'P5 triage case', priority='P5')

    html = staff_client.get('/cases?field=priority&q=P1').get_data(as_text=True)
    assert 'P1 triage case' in html and 'P5 triage case' not in html

    r = staff_client.get('/export/all?field=priority&q=P1')
    rows = list(csv.reader(io.StringIO(r.get_data(as_text=True))))
    assert {row[0] for row in rows[1:]} == {str(p1_id)}

    html = staff_client.get('/cases?field=state&q=Closed').get_data(as_text=True)
    assert 'P1 triage case' in html and 'P5 triage case' not in html

    r = staff_client.get('/export/all?field=state&q=Closed')
    rows = list(csv.reader(io.StringIO(r.get_data(as_text=True))))
    assert {row[0] for row in rows[1:]} == {str(p1_id)}


def test_all_fields_search_does_not_duplicate_cases(staff_client, app):
    cid = _case(app, 'Unique search marker')
    html = staff_client.get('/cases?q=staffadmin').get_data(as_text=True)
    assert html.count('Unique search marker') == 1
    assert str(cid) in html


def test_case_lists_expose_the_same_triage_filters_and_columns(staff_client, app):
    html = staff_client.get('/cases').get_data(as_text=True)
    for text in ('Priority', 'SLA', 'OLA', 'value="priority"',
                 'value="state"', 'value="sla"', 'value="ola"'):
        assert text in html

    group_id = _group_id(app)
    with app.app_context():
        submitter = User.query.filter_by(username='staffadmin').one()
        teammate = User(username='teammate', email='teammate@example.com',
                        password_hash='x', is_staff=True)
        db.session.add(teammate)
        db.session.commit()
        teammate.groups.append(Group.query.get(group_id))
        case = Case(title='Team triage case', description='d',
                    user_id=submitter.id, case_type='Technical', status='open',
                    priority='P2', assignment_group_id=group_id,
                    assigned_to_id=teammate.id)
        db.session.add(case)
        db.session.commit()

    html = staff_client.get('/dashboard').get_data(as_text=True)
    assert 'Team triage case' in html
    assert 'value="priority"' in html and 'value="state"' in html
    assert '<th class="nowrap">Priority</th>' in html


def test_user_dashboard_shares_triage_filters(plain_client, app):
    with app.app_context():
        user_id = User.query.filter_by(username='plainuser').one().id
    _case(app, 'My triage case', priority='P4', user_id=user_id,
          sla_status='green')
    html = plain_client.get('/dashboard').get_data(as_text=True)
    assert 'My triage case' in html
    assert 'value="priority"' in html and 'value="state"' in html
    assert 'ola-green' in html
