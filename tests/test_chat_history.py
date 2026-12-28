"""M15 — server-side, per-user chat history with retention and isolation."""
from datetime import datetime, timedelta

from app import db
from app.models import ChatConversation, User

PASSWORD = 'Str0ng!Passw0rd'


class _FakeResponse:
    ok = True
    status_code = 200

    def iter_lines(self, decode_unicode=False):
        return iter([
            'data: {"choices":[{"delta":{"content":"grounded answer"}}]}',
            'data: [DONE]',
        ])


def _client(app, username, *, staff=False):
    client = app.test_client()
    client.post('/register', data={
        'username': username, 'email': f'{username}@example.com',
        'password': PASSWORD,
    }, follow_redirects=True)
    with app.app_context():
        user = User.query.filter_by(username=username).one()
        user.is_staff = staff
        user.email_verified_at = datetime.utcnow()
        db.session.commit()
    client.post('/login', data={'username': username, 'password': PASSWORD})
    return client


def _capture(monkeypatch):
    captured = {}

    def fake_post(url, json=None, stream=False, timeout=None):
        captured['json'] = json
        return _FakeResponse()

    monkeypatch.setattr('app.routes.chat.requests.post', fake_post)
    return captured


def test_conversations_are_private_to_their_owner(app):
    alice = _client(app, 'alicechat')
    bob = _client(app, 'bobchat')

    created = alice.post('/chat/conversations', json={'title': 'Private notes'})
    assert created.status_code == 201
    conv_id = created.get_json()['id']

    assert bob.get(f'/chat/conversations/{conv_id}').status_code == 404
    assert bob.delete(f'/chat/conversations/{conv_id}').status_code == 404
    assert 'Private notes' not in bob.get('/chat/conversations').get_data(
        as_text=True)

    listing = alice.get('/chat/conversations').get_json()
    assert [c['id'] for c in listing['conversations']] == [conv_id]

    detail = alice.get(f'/chat/conversations/{conv_id}').get_json()
    assert detail['messages'] == []

    assert alice.delete(f'/chat/conversations/{conv_id}').get_json() == {
        'deleted': True}
    with app.app_context():
        assert ChatConversation.query.count() == 0


def test_chat_appends_user_and_assistant_turns(app, monkeypatch):
    captured = _capture(monkeypatch)
    client = _client(app, 'historyuser', staff=True)
    conv_id = client.post('/chat/conversations', json={'title': 'Chat'}).get_json()[
        'id']
    response = client.post('/chat/staff', json={
        'messages': [{'role': 'user', 'content': 'How do I reset a password?'}],
        'conversation_id': conv_id,
    })
    assert response.status_code == 200
    assert 'grounded answer' in response.get_data(as_text=True)
    assert len(captured['json']['messages']) == 2  # system + one user turn

    detail = client.get(f'/chat/conversations/{conv_id}').get_json()
    assert [m['role'] for m in detail['messages']] == ['user', 'assistant']
    assert detail['messages'][1]['content'] == 'grounded answer'
    assert detail['title'] == 'How do I reset a password?'

    cleared = client.post(f'/chat/conversations/{conv_id}/clear')
    assert cleared.get_json() == {'cleared': True}
    assert client.get(f'/chat/conversations/{conv_id}').get_json()[
        'messages'] == []


def test_context_window_is_capped(app, monkeypatch):
    captured = _capture(monkeypatch)
    monkeypatch.setenv('CHAT_CONTEXT_MESSAGES', '2')
    client = _client(app, 'capuser')
    messages = [{'role': 'user', 'content': f'old message {i}'}
                for i in range(6)]
    client.post('/chat/user', json={'messages': messages})
    # Capped to the newest two turns plus the single system prompt.
    assert len(captured['json']['messages']) == 3
    assert captured['json']['messages'][-1]['content'] == 'old message 5'


def test_old_conversations_are_purged(app, monkeypatch):
    monkeypatch.setenv('CHAT_HISTORY_RETENTION_DAYS', '1')
    client = _client(app, 'retentionuser')
    old_id = client.post('/chat/conversations').get_json()['id']
    fresh_id = client.post('/chat/conversations').get_json()['id']
    with app.app_context():
        old = ChatConversation.query.get(old_id)
        old.created_at = datetime.utcnow() - timedelta(days=5)
        old.updated_at = datetime.utcnow() - timedelta(days=5)
        db.session.commit()
    ids = [c['id'] for c in client.get('/chat/conversations').get_json()[
        'conversations']]
    assert old_id not in ids
    assert fresh_id in ids


def test_ui_namespaces_drafts_and_clears_on_logout(app):
    client = _client(app, 'uiuser')
    html = client.get('/chat').get_data(as_text=True)
    assert 'case_chat_history_v2_' in html
    assert 'conversation-select' in html
    assert 'case_chat_history' in client.get('/dashboard').get_data(as_text=True)
