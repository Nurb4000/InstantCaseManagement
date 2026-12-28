"""Outbound webhook dispatch for automation events."""
import hashlib
import hmac
import json
import logging
from datetime import datetime

import requests

from app import db
from app.models import Webhook

logger = logging.getLogger(__name__)

EVENT_NAMES = (
    'case.created', 'case.assigned', 'case.commented', 'case.state_changed',
    'case.resolved', 'case.reopened', 'case.transferred', 'case.breached',
)


def dispatch_event(event, payload, case_id=None):
    """POST a signed JSON event to every enabled matching webhook."""
    try:
        hooks = Webhook.query.filter_by(enabled=True).all()
    except Exception:
        return 0
    sent = 0
    body = json.dumps({
        'event': event,
        'sent_at': datetime.utcnow().isoformat() + 'Z',
        'data': payload or {},
    }, default=str).encode('utf-8')
    for hook in hooks:
        if not hook.listens_to(event):
            continue
        signature = hmac.new((hook.secret or '').encode('utf-8'),
                             body, hashlib.sha256).hexdigest()
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'InstantCaseManagement-Webhook/1.0',
            'X-Case-Event': event,
            'X-Case-Signature': f'sha256={signature}',
        }
        hook.last_called_at = datetime.utcnow()
        try:
            response = requests.post(hook.url, data=body, headers=headers,
                                     timeout=3)
            hook.last_status = f'HTTP {response.status_code}'
            sent += 1
        except Exception as exc:
            hook.last_status = f'error: {type(exc).__name__}'
            logger.warning('Webhook %s failed: %s', hook.id, exc)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
    return sent
