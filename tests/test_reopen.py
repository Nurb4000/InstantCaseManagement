"""H7: resolved cases can be reopened with an audited reason."""
from datetime import datetime

from app import db
from app.models import AuditLog, Case, Comment, Group, Notification, User


def _resolved_case(app, *, assigned_to_id=None):
    with app.app_context():
        user = User.query.filter_by(username='staffadmin').one()
        group = Group.query.filter_by(name='Triage').one()
        case = Case(
            title='Recurring issue', description='d', user_id=user.id,
            case_type='Technical', status='resolved',
            resolved_date=datetime.utcnow(), assignment_group_id=group.id,
            assigned_to_id=assigned_to_id,
        )
        db.session.add(case)
        db.session.commit()
        return case.id


def test_reopen_requires_staff(plain_client, app):
    with app.app_context():
        user = User.query.filter_by(username='plainuser').one()
        group = Group(name='Triage')
        db.session.add(group)
        db.session.commit()
        case = Case(title='Recurring issue', description='d', user_id=user.id,
                    status='resolved', resolved_date=datetime.utcnow(),
                    assignment_group_id=group.id)
        db.session.add(case)
        db.session.commit()
        case_id = case.id

    r = plain_client.post(f'/case/{case_id}/reopen',
                          data={'reopen_reason': 'still broken'},
                          follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Case.query.get(case_id).status == 'resolved'


def test_reopen_requires_reason(staff_client, app):
    case_id = _resolved_case(app)
    r = staff_client.post(f'/case/{case_id}/reopen', data={},
                          follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert Case.query.get(case_id).status == 'resolved'


def test_reopen_restores_active_timers_and_records_history(staff_client, app):
    case_id = _resolved_case(app)
    with app.app_context():
        actor = User.query.filter_by(username='staffadmin').one()
        Case.query.get(case_id).assigned_to_id = actor.id
        db.session.commit()

    r = staff_client.post(f'/case/{case_id}/reopen',
                          data={'reopen_reason': 'customer reproduced it again'},
                          follow_redirects=True)
    assert r.status_code == 200

    with app.app_context():
        case = Case.query.get(case_id)
        assert case.status == 'open'
        assert case.resolved_date is None
        assert case.reopened_at is not None
        assert case.reopened_by.username == 'staffadmin'
        assert case.reopen_reason == 'customer reproduced it again'
        assert case.sla_started_at is not None
        assert case.ola_started_at is None  # assigned, so no pickup timer
        assert any('Case reopened:' in c.content for c in case.comments)
        assert AuditLog.query.filter_by(action='case_reopen',
                                        target_id=case_id).first()
        assert Notification.query.filter_by(case_id=case_id,
                                            event_type='reopened').count() >= 1


def test_reopen_restarts_ola_when_unassigned(staff_client, app):
    case_id = _resolved_case(app)
    staff_client.post(f'/case/{case_id}/reopen',
                      data={'reopen_reason': 'needs another look'})
    with app.app_context():
        case = Case.query.get(case_id)
        assert case.ola_started_at is not None
        assert case.ola_group_id == case.assignment_group_id


def test_reopen_button_visibility(staff_client, app):
    case_id = _resolved_case(app)
    body = staff_client.get(f'/case/{case_id}').get_data(as_text=True)
    assert 'Reopen Case' in body

    with app.app_context():
        Case.query.get(case_id).status = 'open'
        db.session.commit()
    body = staff_client.get(f'/case/{case_id}').get_data(as_text=True)
    assert 'Reopen Case' not in body
