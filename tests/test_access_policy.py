"""H11: one staff-access policy shared by routes, queries and templates."""
from app import db
from app.models import User


def test_admin_implies_staff_in_models_and_queries(admin_client, app):
    with app.app_context():
        user = User.query.filter_by(username='adminonly').one()
        assert user.is_admin is True
        assert user.is_staff is True
        assert user._is_staff is False  # no data migration/backfill needed
        assert User.query.filter(User.is_staff == True).filter_by(id=user.id).count() == 1


def test_admin_only_user_can_use_staff_views_and_actions(admin_client, app):
    html = admin_client.get('/cases').get_data(as_text=True)
    assert html.count('bulkForm') >= 1
    assert '/export/all' in html
    assert 'Reports' in html

    assert admin_client.get('/export/all').status_code == 200
    assert admin_client.get('/reports/').status_code == 200

    with app.app_context():
        from app.models import Case, Group
        group = Group.query.filter_by(name='Triage').first()
        case = Case(title='Admin bulk', description='d', user_id=1,
                    assignment_group_id=group.id, status='open')
        db.session.add(case)
        db.session.commit()
        case_id = case.id

    r = admin_client.post('/bulk-action', data={
        'action': 'change_state', 'case_ids': [case_id],
        'state_id': 0, 'reason': 'admin check',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert 'Access denied' not in r.get_data(as_text=True)


def test_plain_user_still_denied(plain_client):
    assert plain_client.get('/export/all').status_code == 302
    assert plain_client.get('/reports/').status_code == 302
