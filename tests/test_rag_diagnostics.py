"""M16/L1 — bounded RAG retrieval, diagnostics, cache invalidation and sources."""
from datetime import datetime, timedelta

from app import db, knowledge
from app.models import Case, Group, KnowledgeArticle, User

PASSWORD = 'Str0ng!Passw0rd'


def _make_staff(app):
    with app.app_context():
        user = User.query.filter_by(username='staffadmin').first()
        if user is None:
            user = User(username='staffadmin', email='staff@example.com',
                        is_staff=True, is_admin=True)
            user.set_password(PASSWORD)
            db.session.add(user)
            db.session.commit()
        return user.id


def _article(app, title, body):
    with app.app_context():
        row = KnowledgeArticle(title=title, body=body, is_published=True)
        db.session.add(row)
        db.session.commit()
        return row.id


def _group_id(app):
    with app.app_context():
        group = Group.query.filter_by(name='Triage').first()
        if group is None:
            group = Group(name='Triage')
            db.session.add(group)
            db.session.commit()
        return group.id


def _case(app, title, description, group_id):
    with app.app_context():
        user = User.query.get(_make_staff(app))
        case = Case(title=title, description=description, user_id=user.id,
                    case_type='Technical', category='Software',
                    status='resolved', assignment_group_id=group_id)
        db.session.add(case)
        db.session.commit()
        return case.id


def _staff_user(app):
    with app.app_context():
        return User.query.get(_make_staff(app))


class _FakeResponse:
    ok = True
    status_code = 200

    def iter_lines(self, decode_unicode=False):
        return iter([
            'data: {"choices":[{"delta":{"content":"grounded"}}]}',
            'data: [DONE]',
        ])


def test_case_cap_is_reported_in_diagnostics(app, monkeypatch):
    monkeypatch.setenv('RAG_MAX_CASE_DOCS', '1')
    knowledge.clear_cache()
    _article(app, 'Zebra guide', 'Zebra recovery instructions.')
    group_id = _group_id(app)
    for i in range(3):
        _case(app, f'Zebra case {i}', 'Zebra resolution notes.', group_id)

    with app.app_context():
        _, diagnostics = knowledge.search_with_diagnostics(
            'zebra', user=_staff_user(app), include_cases=True)
    assert diagnostics['case_candidates'] == 3
    assert diagnostics['cases_indexed'] == 1
    assert diagnostics['case_cap_hit'] is True


def test_cache_invalidates_when_article_changes(app, monkeypatch):
    monkeypatch.setenv('RAG_CACHE_TTL_S', '300')
    knowledge.clear_cache()
    article_id = _article(app, 'Cache probe', 'alpha marker only.')

    with app.app_context():
        assert knowledge.search('alpha', include_cases=False)

    with app.app_context():
        row = KnowledgeArticle.query.get(article_id)
        row.body = 'beta marker after edit.'
        row.updated_at = datetime.utcnow() + timedelta(seconds=1)
        db.session.commit()

    with app.app_context():
        results = knowledge.search('beta', include_cases=False)
    assert any(r['id'] == article_id for r in results)


def test_context_cap_and_source_attribution(app, monkeypatch):
    monkeypatch.setenv('RAG_MAX_CONTEXT_CHARS', '250')
    monkeypatch.setenv('RAG_MAX_DOC_CHARS', '100')
    knowledge.clear_cache()
    article_id = _article(app, 'Xylophone guide',
                          'Xylophone setup steps: tune, assemble and test. ' * 4)
    _article(app, 'Xylophone backup',
             'Xylophone backup steps: tune, assemble and test. ' * 4)

    with app.app_context():
        bundle = knowledge.retrieve('xylophone', include_cases=False)
    assert bundle['diagnostics']['context_cap_hit'] is True
    assert bundle['sources'][0]['kind'] == 'article'
    assert bundle['sources'][0]['id'] == bundle['results'][0]['id']
    assert bundle['sources'][0]['url'] == f"/knowledge/{bundle['results'][0]['id']}"


def test_chat_stream_emits_source_metadata(monkeypatch, staff_client, app):
    knowledge.clear_cache()
    _article(app, 'SSE guide', 'SSE retrieval marker content.')

    def fake_post(url, json=None, stream=False, timeout=None):
        return _FakeResponse()

    monkeypatch.setattr('app.routes.chat.requests.post', fake_post)
    body = staff_client.post('/chat/staff', json={'messages': [
        {'role': 'user', 'content': 'SSE retrieval marker'},
    ]}).get_data(as_text=True)
    assert '"sources"' in body
    assert 'SSE guide' in body


def test_admin_retrieval_panel(monkeypatch, staff_client, app):
    knowledge.clear_cache()
    _article(app, 'Panel guide', 'Panel retrieval marker content.')
    body = staff_client.get('/admin/retrieval?q=Panel').get_data(as_text=True)
    assert 'Retrieval Diagnostics' in body
    assert 'Scored sources' in body
    assert 'Panel guide' in body
