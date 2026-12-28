"""Tests for the roadmap features: API, webhooks, automation and reporting."""
import hashlib
import hmac
import json
from datetime import datetime
from email.message import EmailMessage

from app import db
from app.models import (ApiToken, Case, CaseClock, CaseState, CaseWatcher,
                        Comment, EmailLog, EscalationRule, Group, InboundReview,
                        Notification, RoutingRule, SavedView, ScheduledReport,
                        SlaPolicy, Tag, User, Webhook)

PASSWORD = 'Str0ng!Passw0rd'


def _make_user(app, username, *, staff=False, admin=False):
    with app.app_context():
        user = User(username=username, email=f'{username}@example.com',
                    is_staff=staff, is_admin=admin,
                    email_verified_at=datetime.utcnow())
        user.set_password(PASSWORD)
        db.session.add(user)
        db.session.commit()
        return user.id


def _case(app, *, user_id, group_id=None, assigned_to_id=None, **kwargs):
    with app.app_context():
        values = dict(
            title='Roadmap case', description='Roadmap description',
            user_id=user_id, assignment_group_id=group_id,
            assigned_to_id=assigned_to_id, status='open',
            case_type='Technical', category='Software')
        values.update(kwargs)
        case = Case(**values)
        db.session.add(case)
        db.session.commit()
        return case.id


def _token(app, username='staffadmin', name='Test token'):
    raw = 'cms_test_' + username
    with app.app_context():
        user = User.query.filter_by(username=username).one()
        token = ApiToken(user_id=user.id, name=name, prefix=raw[:12],
                         token_hash=hashlib.sha256(raw.encode()).hexdigest())
        db.session.add(token)
        db.session.commit()
    return raw


def test_api_token_create_and_endpoints(staff_client, app):
    with app.app_context():
        admin_id = User.query.filter_by(username='staffadmin').one().id
        group = Group.query.filter_by(name='Triage').one()
        gid = group.id
    cid = _case(app, user_id=admin_id, group_id=gid)

    page = staff_client.post('/settings/api-tokens',
                             data={'name': 'Automation'},
                             follow_redirects=True)
    assert page.status_code == 200
    assert 'New token (shown once)' in page.get_data(as_text=True)
    with app.app_context():
        token = ApiToken.query.filter_by(name='Automation').one()
        assert token.revoked_at is None
        assert token.token_hash != ''

    raw = _token(app, name='API test')
    headers = {'Authorization': f'Bearer {raw}'}
    listed = staff_client.get('/api/v1/cases', headers=headers)
    assert listed.status_code == 200
    assert any(c['id'] == cid for c in listed.get_json()['cases'])
    assert staff_client.get('/api/v1/cases').status_code == 401
    assert staff_client.get(
        '/api/v1/cases', headers={'Authorization': 'Bearer wrong'}).status_code == 401

    created = staff_client.post('/api/v1/cases', headers=headers, json={
        'title': 'API created', 'description': 'Created over HTTP',
        'priority': 'P2', 'service_tier': 'Gold'})
    assert created.status_code == 201
    data = created.get_json()['case']
    assert data['title'] == 'API created'
    assert data['service_tier'] == 'Gold'

    comment = staff_client.post(
        f"/api/v1/cases/{cid}/comments", headers=headers,
        json={'content': 'API note', 'is_internal': True})
    assert comment.status_code == 201
    assigned = staff_client.post(
        f'/api/v1/cases/{cid}/assign', headers=headers,
        json={'assigned_to_id': admin_id})
    assert assigned.status_code == 200
    state = CaseState.query.filter_by(name='New').first() if False else None
    with app.app_context():
        new_id = CaseState.query.filter_by(name='New').one().id
    changed = staff_client.post(
        f'/api/v1/cases/{cid}/state', headers=headers,
        json={'state_id': new_id, 'reason': 'triage'})
    assert changed.status_code == 200
    resolved = staff_client.post(
        f'/api/v1/cases/{cid}/resolve', headers=headers,
        json={'reason': 'Done via API'})
    assert resolved.status_code == 200
    assert resolved.get_json()['case']['status'] == 'resolved'

    # Revoked tokens stop working.
    with app.app_context():
        token = ApiToken.query.filter_by(name='API test').one()
        db.session.delete(token)
        db.session.commit()
    assert staff_client.get('/api/v1/cases', headers=headers).status_code == 401


def test_webhook_dispatch_signs_payload(staff_client, app, monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200

    def fake_post(url, data=None, headers=None, timeout=None):
        captured.update(url=url, data=data, headers=headers, timeout=timeout)
        return FakeResponse()

    monkeypatch.setattr('app.webhooks.requests.post', fake_post)
    with app.app_context():
        hook = Webhook(url='https://example.test/hook', secret='s3cret',
                       events='case.created', created_by_id=1)
        db.session.add(hook)
        db.session.commit()
        hook_id = hook.id

    raw = _token(app, name='Webhook token')
    response = staff_client.post(
        '/api/v1/cases', headers={'Authorization': f'Bearer {raw}'},
        json={'title': 'Hook case', 'description': 'Triggers webhook'})
    assert response.status_code == 201
    assert captured['url'] == 'https://example.test/hook'
    assert captured['headers']['X-Case-Event'] == 'case.created'
    expected = 'sha256=' + hmac.new(
        b's3cret', captured['data'], hashlib.sha256).hexdigest()
    assert captured['headers']['X-Case-Signature'] == expected
    assert json.loads(captured['data'].decode())['data']['title'] == 'Hook case'
    with app.app_context():
        hook = db.session.get(Webhook, hook_id)
        assert hook.last_status == 'HTTP 200'
        assert hook.last_called_at is not None


def test_reply_token_inbound_and_review_queue(staff_client, app):
    from app.inbound_mail import process_message
    with app.app_context():
        owner = User.query.filter_by(username='staffadmin').one()
        case = Case(title='Reply token case', description='d',
                    user_id=owner.id,
                    submitted_for_email='customer@example.com',
                    reply_token='tok-abc-123')
        db.session.add(case)
        db.session.commit()
        cid = case.id

    msg = EmailMessage()
    msg['Subject'] = 'Re: help'
    msg['From'] = 'customer@example.com'
    msg['To'] = 'reply+tok-abc-123@example.com'
    msg['Message-ID'] = '<token-reply@example.com>'
    msg.set_content('Token routed body')
    with app.app_context():
        result = process_message(msg.as_bytes())
    assert result['status'] == 'created'
    assert result['case_id'] == cid
    with app.app_context():
        assert Comment.query.filter_by(
            case_id=cid, content='Token routed body').count() == 1

    unmatched = EmailMessage()
    unmatched['Subject'] = 'Cannot match'
    unmatched['From'] = 'stranger@example.com'
    unmatched['To'] = 'support@example.com'
    unmatched['Message-ID'] = '<unmatched-review@example.com>'
    unmatched.set_content('Please route me')
    with app.app_context():
        result = process_message(unmatched.as_bytes())
        assert result['status'] == 'unrouted'
        review = InboundReview.query.filter_by(
            message_id='<unmatched-review@example.com>').one()
        assert review.status == 'pending'
        rid = review.id

    page = staff_client.get('/admin/inbound-review')
    assert page.status_code == 200
    assert 'Cannot match' in page.get_data(as_text=True)
    assert staff_client.post(
        f'/admin/inbound-review/{rid}/link',
        data={'case_id': cid}, follow_redirects=True).status_code == 200
    with app.app_context():
        review = db.session.get(InboundReview, rid)
        assert review.status == 'linked'
        assert review.case_id == cid
        assert Comment.query.filter_by(case_id=cid).count() == 2


def test_case_tags_watchers_clocks_quick_update(staff_client, app):
    with app.app_context():
        admin = User.query.filter_by(username='staffadmin').one()
        group = Group.query.filter_by(name='Triage').one()
        admin_id, gid = admin.id, group.id
    cid = _case(app, user_id=admin_id, group_id=gid,
                assigned_to_id=admin_id, title='Case tools',
                submitted_for_email='customer@example.com', priority='P2')

    assert staff_client.post(
        f'/case/{cid}/tags', data={'tags': 'urgent, Billing, urgent'},
        follow_redirects=True).status_code == 200
    with app.app_context():
        case = db.session.get(Case, cid)
        assert sorted(t.name for t in case.tags) == ['Billing', 'urgent']

    assert staff_client.post(
        f'/case/{cid}/watch', follow_redirects=True).status_code == 200
    with app.app_context():
        assert CaseWatcher.query.filter_by(
            case_id=cid, user_id=admin_id).count() == 1

    assert staff_client.post(
        f'/case/{cid}/clocks', data={'name': 'Waiting on vendor',
                                     'target_hours': '4'},
        follow_redirects=True).status_code == 200
    with app.app_context():
        clock = CaseClock.query.filter_by(case_id=cid).one()
        clock_id = clock.id
    staff_client.post(f'/case/{cid}/clocks/{clock_id}/pause')
    with app.app_context():
        assert db.session.get(CaseClock, clock_id).paused_at is not None
    staff_client.post(f'/case/{cid}/clocks/{clock_id}/resume')
    staff_client.post(f'/case/{cid}/clocks/{clock_id}/stop')
    with app.app_context():
        clock = db.session.get(CaseClock, clock_id)
        assert clock.paused_at is None
        assert clock.stopped_at is not None

    response = staff_client.post(
        f'/case/{cid}/quick-update', data={'quick_update': 'need_info'},
        follow_redirects=True)
    assert response.status_code == 200
    assert 'Customer update sent' in response.get_data(as_text=True)
    with app.app_context():
        note = Comment.query.filter_by(case_id=cid, is_system=True).one()
        assert 'more information' in note.content
        log = EmailLog.query.filter_by(
            case_id=cid, recipient='customer@example.com').first()
        assert log is not None

    # Saved views and tag filtering on All Cases.
    saved = staff_client.post('/cases/saved-views', data={
        'name': 'My P2', 'query_string': 'priority=P2', 'is_shared': '1'},
        follow_redirects=True)
    assert saved.status_code == 200
    assert 'My P2' in saved.get_data(as_text=True)
    with app.app_context():
        view = SavedView.query.filter_by(name='My P2').one()
        assert view.is_shared is True
        assert view.user_id == admin_id
    filtered = staff_client.get('/cases?tag=urgent')
    assert filtered.status_code == 200
    assert 'Case tools' in filtered.get_data(as_text=True)
    view_id = view.id
    assert staff_client.post(
        f'/cases/saved-views/{view_id}/delete',
        follow_redirects=True).status_code == 200


def test_sla_policy_escalation_and_routing_strategies(staff_client, app,
                                                      monkeypatch):
    from app.escalation_rules import notify_extra_levels
    from app.routing import apply_routing
    from app.sla import _live_case_type_sla_hours
    with app.app_context():
        admin = User.query.filter_by(username='staffadmin').one()
        group = Group.query.filter_by(name='Triage').one()
        agent2 = User(username='agent2', email='agent2@example.com',
                      is_staff=True, email_verified_at=datetime.utcnow())
        agent2.set_password(PASSWORD)
        db.session.add(agent2)
        db.session.commit()
        group.users.append(agent2)
        group.manager_id = agent2.id
        admin_id, gid, agent2_id = admin.id, group.id, agent2.id
        db.session.add(SlaPolicy(name='P1 fast', priority='P1', hours=3))
        db.session.add(EscalationRule(name='Manager 100', threshold_pct=100,
                                      recipient_role='group_manager'))
        rule = RoutingRule(name='Least load tech', case_type='Technical',
                           group_id=gid, strategy='least_load', enabled=True)
        db.session.add(rule)
        db.session.commit()

        case = Case(title='Policy case', description='d', user_id=admin_id,
                    assignment_group_id=gid, case_type='Technical',
                    priority='P1', status='open')
        db.session.add(case)
        db.session.commit()
        cid = case.id
        assert _live_case_type_sla_hours(case) == 3

        # agent2 already has one open case, so least-load picks the admin.
        busy = Case(title='Busy', description='d', user_id=admin_id,
                    assigned_to_id=agent2_id, status='open')
        db.session.add(busy)
        db.session.commit()
        fresh = Case(title='Fresh', description='d', user_id=admin_id,
                     case_type='Technical', status='open')
        db.session.add(fresh)
        db.session.commit()
        apply_routing(fresh, overwrite=True)
        db.session.commit()
        assert fresh.assigned_to_id == admin_id

        fired = []
        monkeypatch.setattr('app.email._notify_user',
                            lambda *a, **k: fired.append((a, k)))
        target = db.session.get(Case, cid)
        count = notify_extra_levels(target, 110, 'SLA red')
        db.session.commit()
        assert count >= 1
        assert fired
        assert Notification.query.filter_by(
            recipient_id=agent2_id, case_id=cid).count() >= 1


def test_scheduled_report_and_report_views(staff_client, app, monkeypatch):
    from app.scheduler import send_scheduled_report
    sent = {}

    def fake_send(to, subject, body, **kwargs):
        sent.update(to=to, subject=subject, body=body, kwargs=kwargs)
        return True, 'sent'

    monkeypatch.setattr('app.email.send_email_result', fake_send)
    with app.app_context():
        report = ScheduledReport(name='Open cases',
                                 recipient='ops@example.com',
                                 filters='status=open', frequency='daily')
        db.session.add(report)
        db.session.commit()
        assert send_scheduled_report(report) is True
        assert report.last_sent_at is not None
        assert send_scheduled_report(report) is False
        saved_report_id = report.id
    assert sent['to'] == 'ops@example.com'
    att = sent['kwargs']['attachments'][0]
    assert att[0].endswith('.csv')
    assert 'title' in att[1]
    assert saved_report_id

    response = staff_client.get(
        '/reports/?compare=1&date_from=2026-01-01&date_to=2026-01-31'
        '&as_of=2026-01-15&granularity=weekly')
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'Compared with previous period' in body
    assert 'Trends' in body
    assert 'Metric definitions' in body
    assert 'Data as of' in body


def test_appearance_settings_and_new_admin_pages(staff_client, app):
    response = staff_client.post('/settings/appearance', data={
        'theme': 'high_contrast', 'timezone': 'Europe/London'},
        follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        user = User.query.filter_by(username='staffadmin').one()
        assert user.theme == 'high_contrast'
        assert user.timezone == 'Europe/London'
    bad = staff_client.post('/settings/appearance', data={
        'theme': 'light', 'timezone': 'Not/AZone'}, follow_redirects=True)
    assert 'Unknown timezone' in bad.get_data(as_text=True)
    with app.app_context():
        assert User.query.filter_by(username='staffadmin').one().theme == 'high_contrast'

    for path in ('/admin/webhooks', '/admin/sla-policies',
                 '/admin/escalation-rules', '/admin/scheduled-reports',
                 '/admin/inbound-review', '/admin/workload',
                 '/settings/api-tokens', '/settings/appearance'):
        page = staff_client.get(path)
        assert page.status_code == 200, path
    for path in ('/admin/routing/create',):
        assert staff_client.get(path).status_code == 200
