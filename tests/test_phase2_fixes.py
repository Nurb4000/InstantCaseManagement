"""Phase 2 regression tests: SLA pause states, report soft-deletes, legacy
bootstrap verification and audit coverage (H4, H5, H8, M7)."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from app import db
from app.models import (AuditLog, Case, CaseState, Group, SLAEvent, User)


def test_configured_pause_states_pause_and_resume_sla(app):
    from app.routes.cases import _apply_state_sla_effect
    from app.sla import start_sla

    with app.app_context():
        user = User(username='pauseuser', email='pause@example.com')
        user.set_password('Str0ng!Passw0rd')
        db.session.add(user)
        db.session.commit()

        waiting = CaseState.query.filter_by(name='Waiting on Customer').first()
        assert waiting is not None and waiting.pauses_sla is True
        for name in ('Waiting on Vendor', 'Waiting on Resolution Approval'):
            assert CaseState.query.filter_by(name=name).first().pauses_sla is True

        case = Case(title='Pause me', description='d', user_id=user.id,
                    case_type='Technical', status='open')
        db.session.add(case)
        db.session.commit()
        start_sla(case)

        case.state_id = waiting.id
        db.session.commit()
        _apply_state_sla_effect(case, None)
        assert case.sla_paused_at is not None
        event = SLAEvent.query.filter_by(case_id=case.id,
                                         event_type='sla_paused').first()
        assert 'Waiting on Customer' in event.details

        case.state_id = None
        db.session.commit()
        _apply_state_sla_effect(case, waiting.id)
        assert case.sla_paused_at is None
        assert SLAEvent.query.filter_by(case_id=case.id,
                                        event_type='sla_resumed').first()


def test_reports_exclude_soft_deleted_cases(staff_client, app):
    with app.app_context():
        user = User.query.filter_by(username='staffadmin').first()
        db.session.add_all([
            Case(title='Live', description='d', user_id=user.id, status='open'),
            Case(title='Deleted', description='d', user_id=user.id, status='open',
                 deleted_at=datetime.utcnow() - timedelta(days=1)),
        ])
        db.session.commit()

    body = staff_client.get('/reports/export').get_data(as_text=True)
    assert 'Total cases,1' in body
    assert 'Deleted' not in body


def test_legacy_db_with_missing_objects_is_not_stamped(app):
    from app import _initialize_database

    with app.app_context():
        db.session.execute(text('DROP TABLE notification'))
        db.session.execute(text('DROP TABLE alembic_version'))
        db.session.commit()

    with pytest.raises(RuntimeError, match='notification'):
        _initialize_database(app)


def test_purge_keeps_actor_attribution(app):
    from app.routes.cases import purge_expired_cases

    with app.app_context():
        user = User(username='purgeactor', email='pa@example.com')
        user.set_password('Str0ng!Passw0rd')
        db.session.add(user)
        db.session.commit()
        db.session.add(Case(
            title='Old', description='d', user_id=user.id, status='open',
            deleted_at=datetime.utcnow() - timedelta(days=400)))
        db.session.commit()

        assert purge_expired_cases(retention_days=30, actor_name='scheduler') == 1
        entry = AuditLog.query.filter_by(action='case_purge').first()
        assert entry is not None
        assert entry.actor_name == 'scheduler'


def test_single_case_take_is_audited(staff_client, app):
    with app.app_context():
        user = User.query.filter_by(username='staffadmin').first()
        group = Group.query.filter_by(name='Triage').first()
        case = Case(title='Take me', description='d', user_id=user.id,
                    assignment_group_id=group.id, status='open')
        db.session.add(case)
        db.session.commit()
        case_id = case.id

    assert staff_client.post(f'/case/{case_id}/take').status_code == 302
    with app.app_context():
        entry = AuditLog.query.filter_by(action='case_take',
                                         target_id=case_id).first()
        assert entry is not None
        assert entry.actor_name == 'staffadmin'
