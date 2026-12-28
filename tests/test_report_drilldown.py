"""M6 — report filters, drill-downs, honest SLA metrics and case-level CSV."""
import csv
import io
from datetime import datetime, timedelta

import pytest

from app import db
from app.business_hours import org_business_hours_elapsed
from app.models import Case, Comment, Group, SLAEvent, User
from app.routes.reports import _percentile, _report_data, _filtered_cases, _args


def _client_filters(app):
    with app.app_context():
        return {
            'group': Group.query.filter_by(name='Triage').one().id,
            'user': User.query.filter_by(username='staffadmin').one().id,
        }


def _case(app, title, *, group_id, user_id, **kwargs):
    values = dict(title=title, description='report fixture', user_id=user_id,
                  assignment_group_id=group_id, case_type='Technical',
                  category='Software', status='open',
                  created_date=datetime.utcnow() - timedelta(days=2))
    values.update(kwargs)
    with app.app_context():
        c = Case(**values)
        db.session.add(c)
        db.session.commit()
        return c.id


def test_report_filters_and_every_breakdown_row_links_to_cases(staff_client, app):
    ids = _client_filters(app)
    _case(app, 'Report Alpha', group_id=ids['group'], user_id=ids['user'],
          priority='P1', status='open')
    _case(app, 'Report Beta', group_id=ids['group'], user_id=ids['user'],
          priority='P3', status='resolved',
          resolved_date=datetime.utcnow() - timedelta(days=1))

    response = staff_client.get(f'/reports/?group_id={ids["group"]}&priority=P1')
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert f'value="{ids["group"]}" selected' in body
    assert 'value="P1" selected' in body
    assert 'Report Alpha' not in body  # breakdowns, not raw case rows
    assert f'/cases?q=Triage&amp;field=group&amp;resolved=1' in body
    assert '/cases?q=P1' not in body  # priority is a filter, not a breakdown
    assert 'download' in body or 'Export CSV' in body

    filtered = staff_client.get('/reports/?priority=P1')
    assert filtered.status_code == 200
    assert 'value="P1" selected' in filtered.get_data(as_text=True)


def test_compliance_counts_open_breaches_and_at_risk_cases(app, staff_client,
                                                           monkeypatch):
    ids = _client_filters(app)
    breached = _case(app, 'Open Breach', group_id=ids['group'], user_id=ids['user'])
    at_risk = _case(app, 'At Risk Case', group_id=ids['group'], user_id=ids['user'],
                    sla_target_hours_snapshot=1,
                    sla_started_at=datetime.utcnow())
    # The live clock is below target (not breached) but inside the final 25%.
    monkeypatch.setattr('app.routes.reports.get_sla_remaining_hours',
                        lambda case: 0.1)
    resolved_ok = _case(app, 'Resolved Met', group_id=ids['group'],
                        user_id=ids['user'], status='resolved',
                        resolved_date=datetime.utcnow() - timedelta(days=1))
    resolved_bad = _case(app, 'Resolved Breached', group_id=ids['group'],
                         user_id=ids['user'], status='resolved',
                         resolved_date=datetime.utcnow() - timedelta(days=1))
    with app.app_context():
        db.session.add_all([
            SLAEvent(case_id=breached, event_type='sla_red',
                     timestamp=datetime.utcnow()),
            SLAEvent(case_id=resolved_bad, event_type='sla_red',
                     timestamp=datetime.utcnow()),
        ])
        db.session.commit()
        cases = Case.query.all()
        data = _report_data(cases, 'monthly')

    assert data['breached_count'] >= 2
    assert data['open_breached_count'] >= 1
    assert data['at_risk_count'] >= 1
    assert data['sla_buckets']['at risk'] >= 1
    assert data['compliant_total'] == 2
    assert data['compliance_rate'] == pytest.approx(50.0)

    page = staff_client.get('/reports/')
    body = page.get_data(as_text=True)
    assert 'open breach(es)' in body
    assert '/cases?sla_bucket=breached&amp;resolved=1' in body
    drill = staff_client.get('/cases?sla_bucket=breached&resolved=1')
    assert 'Open Breach' in drill.get_data(as_text=True)
    assert 'At Risk Case' not in drill.get_data(as_text=True)


def test_system_comments_are_not_a_first_response(app, staff_client):
    ids = _client_filters(app)
    created = datetime(2026, 3, 2, 9, 0, 0)  # Monday, inside business hours
    cid = _case(app, 'System Comment Case', group_id=ids['group'],
                user_id=ids['user'], created_date=created)
    with app.app_context():
        db.session.add_all([
            Comment(content='Case resolved: done', user_id=ids['user'], case_id=cid,
                    created_date=created + timedelta(hours=1), is_system=True),
            Comment(content='Here is the answer', user_id=ids['user'], case_id=cid,
                    created_date=created + timedelta(hours=3)),
        ])
        db.session.commit()
        data = _report_data(Case.query.all(), 'monthly')
        expected = org_business_hours_elapsed(created, created + timedelta(hours=3))

    assert data['avg_response'] == pytest.approx(expected)
    assert data['avg_response'] > 2.0


def test_export_has_filter_metadata_and_case_detail(staff_client, app):
    ids = _client_filters(app)
    _case(app, 'Export Detail Case', group_id=ids['group'], user_id=ids['user'],
          priority='P2')

    response = staff_client.get(
        f'/reports/export?date_from=2026-01-01&group_id={ids["group"]}&priority=P2')
    assert response.status_code == 200
    assert response.headers['Content-Disposition'].startswith(
        'attachment; filename=report-')
    assert response.headers['Content-Disposition'].endswith('.csv')
    text = response.get_data(as_text=True).lstrip('\ufeff')
    rows = list(csv.reader(io.StringIO(text)))
    header = text.lower()
    assert 'filter' in header and 'value' in header
    assert 'date_from' in header and 'group_id' in header
    assert 'Case detail' in text
    assert 'Export Detail Case' in text
    assert 'Median first response' in text
    assert any(row and row[0] == 'SLA buckets' for row in rows)


def test_percentiles_and_timing_table(app, staff_client):
    assert _percentile([], 0.5) is None
    assert _percentile([1, 2, 3, 4], 0.5) == pytest.approx(2.5)
    assert _percentile([1, 2, 3, 4], 0.9) == pytest.approx(3.7)

    ids = _client_filters(app)
    created = datetime(2026, 3, 2, 9, 0, 0)
    for title, hours in (('Fast', 1), ('Slow', 5)):
        _case(app, title, group_id=ids['group'], user_id=ids['user'],
              status='resolved', created_date=created,
              resolved_date=created + timedelta(hours=hours))
    with app.app_context():
        data = _report_data(Case.query.all(), 'monthly')
    assert data['timing']
    assert any(row['dimension'] == 'Group' and row['median'] is not None
               for row in data['timing'])
    assert data['median_resolve'] is not None
    assert data['p90_resolve'] >= data['median_resolve']


def test_sla_filter_bucket_and_include_deleted(app, staff_client):
    ids = _client_filters(app)
    keep = _case(app, 'Keep Me', group_id=ids['group'], user_id=ids['user'])
    gone = _case(app, 'Gone Case', group_id=ids['group'], user_id=ids['user'],
                 deleted_at=datetime.utcnow())
    with app.app_context(), app.test_request_context('/reports/'):
        args = _args()
        assert not any(c.id == gone for c in _filtered_cases(args))
        args['include_deleted'] = '1'
        assert any(c.id == gone for c in _filtered_cases(args))
        args['sla_status'] = 'no target'
        assert all(c.id != keep for c in _filtered_cases(args))
