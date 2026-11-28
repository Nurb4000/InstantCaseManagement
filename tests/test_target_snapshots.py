"""M1: SLA/OLA targets are frozen per case and survive config edits."""
from datetime import datetime, timedelta

from app import db
from app.models import Case, CaseState, CaseType, Group, User
from app.ola import get_ola_remaining_hours, restart_ola, start_ola, update_ola
from app.routes.reports import _sla_target_hours
from app.sla import get_sla_pct, get_sla_remaining_hours, recalculate_sla, start_sla


def _setup(app):
    with app.app_context():
        group = Group.query.filter_by(name='Snapshot Group').first()
        if group is None:
            group = Group(name='Snapshot Group', ola_hours=2.0)
            db.session.add(group)
        ct = CaseType.query.filter_by(name='Snapshot Type').first()
        if ct is None:
            ct = CaseType(name='Snapshot Type', sla_hours=10.0)
            db.session.add(ct)
        state = CaseState.query.filter_by(name='New').first()
        if state is None:
            state = CaseState(name='New', sort_order=0)
            db.session.add(state)
        user = User.query.filter_by(username='snapshot-user').first()
        if user is None:
            user = User(username='snapshot-user', email='snapshot@example.com',
                        password_hash='x')
            db.session.add(user)
        db.session.commit()
        case = Case(title='Snapshot case', description='d', user_id=user.id,
                    assignment_group_id=group.id, case_type=ct.name,
                    state_id=state.id, status='open')
        db.session.add(case)
        db.session.commit()
        return case.id, group.id, ct.id


def test_sla_snapshot_survives_configuration_change(app, monkeypatch):
    cid, _, ct_id = _setup(app)
    monkeypatch.setattr('app.sla.get_org_business_hours_elapsed',
                        lambda start, end: 5.0)
    with app.app_context():
        case = Case.query.get(cid)
        start_sla(case)
        assert case.sla_target_hours_snapshot == 10.0
        assert case.target_set_at is not None

        ct = CaseType.query.get(ct_id)
        ct.sla_hours = 100.0  # admin changes the shared target
        db.session.commit()

        assert get_sla_pct(case) == 50.0
        assert get_sla_remaining_hours(case) == 5.0
        assert _sla_target_hours(case) == 10.0

        log = [e.details for e in case.sla_events if e.event_type == 'sla_started']
        assert 'target 10.0h' in log[-1]


def test_ola_snapshot_survives_group_target_change(app, monkeypatch):
    cid, group_id, _ = _setup(app)
    monkeypatch.setattr('app.ola.get_business_hours_elapsed',
                        lambda start, now, group: 1.0)
    with app.app_context():
        case = Case.query.get(cid)
        start_ola(case)
        assert case.ola_target_hours_snapshot == 2.0

        group = Group.query.get(group_id)
        group.ola_hours = 100.0
        db.session.commit()

        assert get_ola_remaining_hours(case) == 1.0
        assert update_ola(case) == 'green'  # 1h is far below the frozen target


def test_explicit_retarget_adopts_new_values(app, monkeypatch):
    cid, group_id, ct_id = _setup(app)
    monkeypatch.setattr('app.sla.get_org_business_hours_elapsed',
                        lambda start, end: 1.0)
    with app.app_context():
        case = Case.query.get(cid)
        start_sla(case)
        start_ola(case)

        CaseType.query.get(ct_id).sla_hours = 20.0
        recalculate_sla(case, old_type_name='Old')
        assert case.sla_target_hours_snapshot == 20.0
        assert get_sla_remaining_hours(case) == 19.0
        logged = [e.details for e in case.sla_events
                  if e.event_type == 'sla_recalculated']
        assert '10.0h -> 20.0h' in logged[-1]

        Group.query.get(group_id).ola_hours = 4.0
        restart_ola(case)
        assert case.ola_target_hours_snapshot == 4.0
