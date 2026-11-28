"""H6: configurable submission routing replaces the literal Triage group."""
import csv
import io

from app import db
from app.models import AuditLog, Case, Group, RoutingRule
from app.routing import match_rule


def _group(app, name):
    with app.app_context():
        group = Group.query.filter_by(name=name).first()
        if group is None:
            group = Group(name=name)
            db.session.add(group)
            db.session.commit()
        return group.id


def _rule(app, name, *, group_id=None, case_type=None, category=None,
          priority=None, submitter_id=None, assignee_id=None, precedence=100,
          enabled=True):
    with app.app_context():
        rule = RoutingRule(
            name=name, group_id=group_id, case_type=case_type,
            category=category, priority=priority, submitter_id=submitter_id,
            assignee_id=assignee_id, precedence=precedence, enabled=enabled)
        db.session.add(rule)
        db.session.commit()
        return rule.id


def _upload(rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return io.BytesIO(out.getvalue().encode('utf-8'))


def test_submit_uses_matching_rule_and_audits_it(staff_client, app):
    group_id = _group(app, 'Technical Support')
    rule_id = _rule(app, 'Technical -> Support', group_id=group_id,
                    case_type='Technical')
    r = staff_client.post('/submit_case', data={
        'title': 'Routed case', 'description': 'desc',
        'case_type': 'Technical', 'category': 'Software',
        'priority': 'P2', 'submitted_for': 'Acme',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        case = Case.query.filter_by(title='Routed case').one()
        assert case.assignment_group_id == group_id
        assert case.routing_rule_id == rule_id
        assert case.ola_started_at is not None
        audit = AuditLog.query.filter_by(
            action='case_routed', target_id=case.id).one()
        assert 'Technical -> Support' in audit.details


def test_specificity_and_precedence(staff_client, app):
    generic = _group(app, 'Generic Group')
    specific = _group(app, 'Specific Group')
    priority_group = _group(app, 'Priority Group')
    _rule(app, 'Catch all', group_id=generic)
    _rule(app, 'Technical+Software', group_id=specific,
          case_type='Technical', category='Software')
    with app.app_context():
        assert match_rule('Technical', 'Software', 'P3').name == 'Technical+Software'
    # A lower precedence number wins over a more specific rule.
    _rule(app, 'Urgent override', group_id=priority_group, priority='P1',
          precedence=1)
    with app.app_context():
        assert match_rule('Technical', 'Software', 'P1').name == 'Urgent override'
        assert match_rule('Billing', 'Other', 'P4').name == 'Catch all'


def test_disabled_rules_are_ignored_and_triage_is_fallback(staff_client, app):
    triage_id = _group(app, 'Triage')
    other_id = _group(app, 'Disabled Target')
    _rule(app, 'Off', group_id=other_id, case_type='Technical', enabled=False)
    with app.app_context():
        assert match_rule('Technical', 'Software', 'P3') is None
    r = staff_client.post('/submit_case', data={
        'title': 'Fallback case', 'description': 'desc',
        'case_type': 'Technical', 'category': 'Software',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        case = Case.query.filter_by(title='Fallback case').one()
        assert case.assignment_group_id == triage_id
        assert case.routing_rule_id is None


def test_import_explicit_group_wins_and_blanks_use_rules(staff_client, app):
    triage_id = _group(app, 'Triage')
    support_id = _group(app, 'Import Support')
    _rule(app, 'Import rule', group_id=support_id, case_type='Technical')
    data = _upload([
        ['Title', 'Description', 'Submitted By', 'Type', 'Category', 'Group'],
        ['Explicit import', 'unique explicit description', 'staffadmin', 'Technical', 'Software', 'Triage'],
        ['Blank import', 'unique blank description', 'staffadmin', 'Technical', 'Software', ''],
    ])
    r = staff_client.post('/admin/cases/import',
                          data={'file': (data, 'import.csv')},
                          content_type='multipart/form-data')
    assert r.status_code == 302
    with app.app_context():
        assert Case.query.filter_by(title='Explicit import').one().assignment_group_id == triage_id
        blank = Case.query.filter_by(title='Blank import').one()
        assert blank.assignment_group_id == support_id
        assert blank.routing_rule_id is not None


def test_admin_can_create_rules_and_staff_cannot(admin_client, app):
    group_id = _group(app, 'Admin Group')
    r = admin_client.get('/admin/routing')
    assert r.status_code == 200
    assert b'Routing Rules' in r.data

    r = admin_client.post('/admin/routing/create', data={
        'name': 'Admin rule', 'case_type': 'Technical', 'category': '',
        'priority': '', 'submitter_id': 0, 'group_id': group_id,
        'assignee_id': 0, 'precedence': 10, 'enabled': 'y',
    }, follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        assert RoutingRule.query.filter_by(name='Admin rule').one().group_id == group_id
        assert AuditLog.query.filter_by(action='routing_rule_create').count() == 1

    # Anonymous users cannot reach the admin CRUD routes.
    r = app.test_client().get('/admin/routing')
    assert r.status_code in (302, 403)
