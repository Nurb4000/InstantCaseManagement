"""Tests for the chat proxy input validation (B6) and M14 backend handling."""

import requests


def test_chat_malformed_json_returns_400(plain_client):
    r = plain_client.post('/chat/user', data='not json',
                          content_type='application/json')
    assert r.status_code == 400


def test_chat_messages_not_a_list_returns_400(plain_client):
    r = plain_client.post('/chat/user', json={'messages': 'nope'})
    assert r.status_code == 400


def test_chat_empty_body_returns_400(plain_client):
    r = plain_client.post('/chat/user', data='',
                          content_type='application/json')
    assert r.status_code == 400


def test_chat_staff_endpoint_blocks_non_staff(plain_client):
    # non-staff hitting the staff endpoint -> 403 (before any JSON handling)
    r = plain_client.post('/chat/staff', json={'messages': []})
    assert r.status_code == 403


def test_chat_staff_endpoint_requires_non_staff(app, staff_client):
    # staff user hitting the user endpoint -> 403
    r = staff_client.post('/chat/user', json={'messages': []})
    assert r.status_code == 403


class _BackendResponse:
    ok = True
    status_code = 200

    def iter_lines(self, decode_unicode=False):
        return iter(['data: {"choices":[{"delta":{"content":"ok"}}]}',
                     'data: [DONE]'])


def test_chat_streams_backend_error_status_not_backend_body(monkeypatch,
                                                             plain_client):
    class _ErrorResponse(_BackendResponse):
        ok = False
        status_code = 500

        def iter_lines(self, decode_unicode=False):
            return iter(['<html>internal traceback</html>'])

    captured = {}

    def fake_post(url, json=None, stream=False, timeout=None):
        captured.update(url=url, json=json, timeout=timeout)
        return _ErrorResponse()

    monkeypatch.setattr('app.routes.chat.requests.post', fake_post)
    r = plain_client.post('/chat/user', json={'messages': [
        {'role': 'user', 'content': 'hello'},
    ]})
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert 'internal traceback' not in body
    assert 'HTTP 500' in body


def test_chat_timeout_yields_sanitized_error(monkeypatch, plain_client):
    def fake_post(*args, **kwargs):
        raise requests.exceptions.Timeout('connect timed out to 10.0.1.27')

    monkeypatch.setattr('app.routes.chat.requests.post', fake_post)
    r = plain_client.post('/chat/user', json={'messages': [
        {'role': 'user', 'content': 'hello'},
    ]})
    body = r.get_data(as_text=True)
    assert 'timed out' in body
    assert '10.0.1.27' not in body


def test_chat_backend_exception_is_not_leaked(monkeypatch, plain_client):
    def fake_post(*args, **kwargs):
        raise requests.exceptions.RequestException('secret internal detail')

    monkeypatch.setattr('app.routes.chat.requests.post', fake_post)
    body = plain_client.post('/chat/user', json={'messages': [
        {'role': 'user', 'content': 'hello'},
    ]}).get_data(as_text=True)
    assert 'secret internal detail' not in body
    assert 'request failed' in body.lower()


def test_chat_tuning_from_environment(monkeypatch, plain_client):
    captured = {}

    def fake_post(url, json=None, stream=False, timeout=None):
        captured.update(url=url, json=json, timeout=timeout)
        return _BackendResponse()

    monkeypatch.setattr('app.routes.chat.requests.post', fake_post)
    monkeypatch.setenv('LLAMA_CPP_USER_URL', 'http://chat.example/v1/chat/completions')
    monkeypatch.setenv('CHAT_MODEL', 'test-model')
    monkeypatch.setenv('CHAT_TEMPERATURE', '12')
    monkeypatch.setenv('CHAT_MAX_TOKENS', '321')
    monkeypatch.setenv('CHAT_TIMEOUT_S', '9')
    plain_client.post('/chat/user', json={'messages': [
        {'role': 'user', 'content': 'hello'},
    ]})
    assert captured['url'] == 'http://chat.example/v1/chat/completions'
    assert captured['timeout'] == 9
    assert captured['json']['model'] == 'test-model'
    assert captured['json']['temperature'] == 1.2
    assert captured['json']['max_tokens'] == 321


def test_chat_health_is_admin_only_and_sanitized(monkeypatch, app,
                                                  staff_client):
    # Separate client: fixtures share one client and registration on an
    # already-authenticated client silently redirects.
    plain = app.test_client()
    plain.post('/register', data={'username': 'healthuser',
                                  'email': 'healthuser@example.com',
                                  'password': 'Str0ng!Passw0rd'},
               follow_redirects=True)
    plain.post('/login', data={'username': 'healthuser',
                               'password': 'Str0ng!Passw0rd'})
    assert plain.get('/chat/health').status_code == 403

    class _OK:
        ok = True
        status_code = 200

    class _Bad:
        ok = False
        status_code = 401

    seen = []

    def fake_get(url, timeout=None):
        seen.append(url)
        return _OK() if 'user-backend' in url else _Bad()

    monkeypatch.setattr('app.routes.chat.requests.get', fake_get)
    monkeypatch.setenv('LLAMA_CPP_USER_URL', 'http://user-backend/v1/chat/completions')
    monkeypatch.setenv('LLAMA_CPP_STAFF_URL', 'http://staff-backend/v1/chat/completions')
    r = staff_client.get('/chat/health')
    assert r.status_code == 200
    data = r.get_json()
    assert data['configured'] is True
    assert data['backends']['user'] == 'available'
    assert data['backends']['staff'] == 'backend HTTP 401'
