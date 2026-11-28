"""M12 — business timezone, DST-aware elapsed math, and holiday closures."""
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.business_hours import (
    _business_hours_elapsed_in_zone, group_business_hours_elapsed,
    org_business_hours_elapsed,
)
from app.models import AuditLog, Group, Holiday, OrgSetting


def _org(app, **values):
    with app.app_context():
        org = OrgSetting.get()
        for key, value in values.items():
            setattr(org, key, value)
        db.session.commit()


def _group(app, name='Calendar Group', **values):
    with app.app_context():
        group = Group(name=name, **values)
        db.session.add(group)
        db.session.commit()
        return group.id


def test_timezone_moves_the_business_window(app):
    # Monday 2026-03-02, 09:00-18:00 Tokyo time == 00:00-09:00 UTC.
    # In UTC those hours would be outside a 09:00-18:00 window entirely.
    _org(app, business_timezone='Asia/Tokyo', business_hours_start=9,
         business_hours_end=18, business_hours_days='Mon,Tue,Wed,Thu,Fri')
    start, end = datetime(2026, 3, 2, 0, 0), datetime(2026, 3, 2, 9, 0)
    with app.app_context():
        assert org_business_hours_elapsed(start, end) == pytest.approx(9.0)
        assert _business_hours_elapsed_in_zone(
            start, end, 'UTC', 9, 18, {'Mon'}) == pytest.approx(0.0)


def test_dst_transitions_count_real_hours(app):
    _org(app, business_timezone='America/New_York', business_hours_start=1,
         business_hours_end=4, business_hours_days='Sun')
    with app.app_context():
        # Spring forward: 01:00 EST -> 04:00 EDT is only two real hours.
        assert org_business_hours_elapsed(
            datetime(2026, 3, 8, 6), datetime(2026, 3, 8, 8)) == pytest.approx(2.0)
        # Fall back: 01:00 EDT -> 04:00 EST spans four real hours.
        assert org_business_hours_elapsed(
            datetime(2026, 11, 1, 5), datetime(2026, 11, 1, 9)) == pytest.approx(4.0)


def test_aware_datetimes_are_normalized_to_utc(app):
    _org(app, business_timezone='Asia/Tokyo', business_hours_start=9,
         business_hours_end=18, business_hours_days='Mon')
    jst = timezone(timedelta(hours=9))
    aware_start = datetime(2026, 3, 2, 9, 0, tzinfo=jst)
    aware_end = datetime(2026, 3, 2, 18, 0, tzinfo=jst)
    with app.app_context():
        assert org_business_hours_elapsed(aware_start, aware_end) == pytest.approx(9.0)


def test_global_holiday_excludes_that_day(app):
    _org(app, business_timezone='UTC', business_hours_start=9,
         business_hours_end=18, business_hours_days='Mon,Tue,Wed,Thu,Fri')
    with app.app_context():
        db.session.add(Holiday(date=datetime(2026, 3, 3).date(),
                               label='Office closed'))
        db.session.commit()
        # Mon 09:00 -> Wed 18:00 with Tuesday closed => 18 hours, not 27.
        assert org_business_hours_elapsed(
            datetime(2026, 3, 2, 9), datetime(2026, 3, 4, 18)) == pytest.approx(18.0)


def test_group_holiday_does_not_change_org_sla(app):
    _org(app, business_timezone='UTC', business_hours_start=9,
         business_hours_end=18, business_hours_days='Mon,Tue,Wed,Thu,Fri')
    gid = _group(app, business_timezone='UTC', business_hours_start=9,
                 business_hours_end=18,
                 business_hours_days='Mon,Tue,Wed,Thu,Fri')
    with app.app_context():
        db.session.add(Holiday(date=datetime(2026, 3, 3).date(),
                               label='Team day', group_id=gid))
        db.session.commit()
        start, end = datetime(2026, 3, 2, 9), datetime(2026, 3, 4, 18)
        assert org_business_hours_elapsed(start, end) == pytest.approx(27.0)
        group = Group.query.get(gid)
        assert group_business_hours_elapsed(start, end, group) == pytest.approx(18.0)


def test_admin_can_set_timezone_and_rejects_unknown_zone(staff_client, app):
    bad = staff_client.post('/admin/settings', data={
        'business_timezone': 'Mars/Olympus', 'smtp_use_tls': 'y',
    }, follow_redirects=True)
    assert bad.status_code == 200
    assert 'Unknown timezone' in bad.get_data(as_text=True)
    with app.app_context():
        assert OrgSetting.get().business_timezone == 'UTC'

    good = staff_client.post('/admin/settings', data={
        'business_timezone': 'Europe/London', 'smtp_use_tls': 'y',
    }, follow_redirects=True)
    assert good.status_code == 200
    with app.app_context():
        assert OrgSetting.get().business_timezone == 'Europe/London'
    page = staff_client.get('/admin/settings').get_data(as_text=True)
    assert 'value="Europe/London"' in page
    assert '/admin/holidays' in page


def test_group_form_saves_timezone_and_closure_crud_is_audited(staff_client, app):
    created = staff_client.post('/admin/groups/create', data={
        'name': 'Calendar Team', 'description': '',
        'business_hours_start': '9', 'business_hours_end': '17',
        'business_hours_days': ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'],
        'business_timezone': 'America/New_York', 'manager_id': '0',
        'ola_hours': '2.0',
    }, follow_redirects=True)
    assert created.status_code == 200
    with app.app_context():
        group = Group.query.filter_by(name='Calendar Team').one()
        gid = group.id
        assert group.business_timezone == 'America/New_York'

    added = staff_client.post('/admin/holidays/create', data={
        'date': '2026-12-25', 'label': 'Christmas', 'group_id': str(gid),
    }, follow_redirects=True)
    assert added.status_code == 200
    with app.app_context():
        holiday = Holiday.query.filter_by(date=datetime(2026, 12, 25).date()).one()
        assert holiday.group_id == gid
        assert holiday.label == 'Christmas'
        assert AuditLog.query.filter_by(action='holiday_create').count() == 1

    page = staff_client.get('/admin/holidays').get_data(as_text=True)
    assert 'Christmas' in page and 'Calendar Team' in page

    removed = staff_client.post(f'/admin/holidays/{holiday.id}/delete',
                                follow_redirects=True)
    assert removed.status_code == 200
    with app.app_context():
        assert Holiday.query.count() == 0
        assert AuditLog.query.filter_by(action='holiday_delete').count() == 1


def test_duplicate_closure_is_rejected_and_group_delete_removes_holidays(
        staff_client, app):
    gid = _group(app, name='Temporary Group')
    payload = {'date': '2026-12-26', 'label': 'Closed', 'group_id': str(gid)}
    assert staff_client.post('/admin/holidays/create', data=payload,
                             follow_redirects=True).status_code == 200
    duplicate = staff_client.post('/admin/holidays/create', data=payload,
                                  follow_redirects=True)
    assert 'already exists' in duplicate.get_data(as_text=True)
    with app.app_context():
        assert Holiday.query.count() == 1

    deleted = staff_client.post(f'/admin/groups/{gid}/delete',
                                follow_redirects=True)
    assert deleted.status_code == 200
    with app.app_context():
        assert Group.query.get(gid) is None
        assert Holiday.query.count() == 0  # not silently turned into a global closure
