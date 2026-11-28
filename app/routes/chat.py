import logging
import os

import requests
from flask import (Blueprint, Response, jsonify, render_template, request,
                   stream_with_context)
from flask_login import current_user, login_required

from app import csrf, knowledge, limiter

chat_bp = Blueprint('chat', __name__)
logger = logging.getLogger(__name__)


def _env_int(name, default, minimum=1, maximum=3600):
    """M14: read a bounded tuning knob from the environment."""
    try:
        return max(minimum, min(maximum, int(os.environ.get(name, default))))
    except (TypeError, ValueError):
        return default


# S5 — Why these endpoints are @csrf.exempt (documented tradeoff)
# -----------------------------------------------------------------------------
# /chat/user and /chat/staff are JSON APIs driven by the browser's fetch(), not
# HTML form posts. Standard CSRF tokens are therefore awkward for clients, so the
# endpoints are exempt from Flask-WTF CSRF protection. This is acceptable because
# every residual risk is mitigated:
#   1. @login_required  — an authenticated session is required; anonymous CSFR is
#      impossible without already holding a valid session cookie.
#   2. Input validated  — body/messages shape is validated (see _proxy_chat); bad
#      input returns 400 instead of proxying to the backend.
#   3. Rate limited     — 30 requests/minute per IP (Flask-Limiter) bounds any
#      resource-abuse or prompt-injection amplification.
#   4. Role-gated       — staff vs user endpoints are separated by current_user.
# Residual risk: a cross-site authenticated request could still drive the LLM
# proxy on behalf of the victim. If this app is ever exposed to untrusted
# cross-site actors, re-enable CSRF (or use the SameSite cookie attribute) and
# switch the client to an explicit token. For an internal, authenticated tool
# the current posture is a reasonable risk/reward balance.

def _chat_config():
    """M14: resolve chat settings at request time so config changes need no
    code edit/restart and tests can patch the environment safely."""
    env = os.environ
    return {
        'user_url': env.get('LLAMA_CPP_USER_URL', 'http://127.0.0.1:8080/v1/chat/completions'),
        'staff_url': env.get('LLAMA_CPP_STAFF_URL', 'http://127.0.0.1:8080/v1/chat/completions'),
        'user_prompt': env.get(
            'CHAT_USER_SYSTEM_PROMPT',
            'You are a helpful support assistant for end users. Answer questions clearly and concisely.'),
        'staff_prompt': env.get(
            'CHAT_STAFF_SYSTEM_PROMPT',
            'You are an expert technical support analyst for staff members. Provide detailed technical guidance for case management.'),
        'model': env.get('CHAT_MODEL', 'local-model'),
        'temperature': _env_int('CHAT_TEMPERATURE', 7, 0, 20) / 10,
        'max_tokens': _env_int('CHAT_MAX_TOKENS', 1024),
        'timeout': _env_int('CHAT_TIMEOUT_S', 30),
    }


@chat_bp.route('/chat/health')
@login_required
def chat_health():
    """M14: admin-only, sanitized backend probe (no credentials or raw errors)."""
    if not current_user.is_admin:
        return {'error': 'Admin access required'}, 403
    config = _chat_config()
    status = {}
    for name in ('user', 'staff'):
        url = config[f'{name}_url']
        try:
            resp = requests.get(url.rsplit('/', 1)[0] + '/health', timeout=5)
            status[name] = 'available' if resp.ok else f'backend HTTP {resp.status_code}'
        except requests.exceptions.RequestException:
            status[name] = 'unavailable'
    return jsonify({
        'configured': bool(config['user_url'] and config['staff_url']),
        'model': config['model'],
        'temperature': config['temperature'],
        'max_tokens': config['max_tokens'],
        'backends': status,
    })


@chat_bp.route('/chat')
@login_required
def chat_page():
    return render_template('chat.html')


@chat_bp.route('/chat/user', methods=['POST'])
@csrf.exempt
@login_required
@limiter.limit('30 per minute')
def chat_user():
    if current_user.is_staff:
        return {'error': 'Staff must use the staff chat endpoint'}, 403
    config = _chat_config()
    return _proxy_chat(config['user_url'], config['user_prompt'],
                       config, include_cases=False)


@chat_bp.route('/chat/staff', methods=['POST'])
@csrf.exempt
@login_required
@limiter.limit('30 per minute')
def chat_staff():
    if not current_user.is_staff:
        return {'error': 'Only staff can use the staff chat endpoint'}, 403
    config = _chat_config()
    return _proxy_chat(config['staff_url'], config['staff_prompt'],
                       config, include_cases=True)


def _last_user_message(messages):
    """Extract the newest user query for retrieval, ignoring malformed entries."""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get('role') == 'user':
            content = message.get('content')
            if isinstance(content, str) and content.strip():
                return content
    return ''


def _proxy_chat(llama_url, system_prompt, config, *, include_cases=False):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {'error': 'Invalid or missing JSON body'}, 400
    messages = data.get('messages')
    if not isinstance(messages, list):
        return {'error': "'messages' must be a list"}, 400

    # F11: ground the model in published KB articles (and, for staff, resolved
    # cases in their groups) relevant to the latest user message.
    retrieved = knowledge.build_context(
        _last_user_message(messages), user=current_user,
        include_cases=include_cases,
    )
    if retrieved:
        system_prompt = f'{system_prompt}\n\n{retrieved}'

    full_messages = [{'role': 'system', 'content': system_prompt}] + messages

    payload = {
        'messages': full_messages,
        'stream': True,
        'model': config['model'],
        'temperature': config['temperature'],
        'max_tokens': config['max_tokens'],
    }

    def generate():
        try:
            resp = requests.post(
                llama_url,
                json=payload,
                stream=True,
                timeout=config['timeout'],
            )
            # M14: never stream a non-200 backend page (401/500 HTML) as chat
            # output; surface only a sanitized status to the browser.
            if not resp.ok:
                logger.warning('Chat backend returned HTTP %s', resp.status_code)
                yield ('data: {"error": "AI backend returned HTTP '
                       f'{resp.status_code}"}}\n\n')
                return
            for line in resp.iter_lines(decode_unicode=True):
                if line:
                    yield line + '\n'
        except requests.exceptions.ConnectionError:
            yield 'data: {"error": "Unable to connect to the AI backend"}\n\n'
        except requests.exceptions.Timeout:
            yield 'data: {"error": "AI backend request timed out"}\n\n'
        except requests.exceptions.RequestException:
            # M14: log details server-side, never expose str(e) to clients.
            logger.exception('Chat backend request failed')
            yield 'data: {"error": "AI backend request failed"}\n\n'

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
        }
    )
