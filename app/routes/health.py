"""M22: unauthenticated liveness/readiness endpoint for deployments."""
from datetime import datetime

from flask import Blueprint, current_app, g, jsonify

from app import db

health_bp = Blueprint('health', __name__)


def check_database():
    """Raise if the configured database cannot answer a trivial query."""
    db.session.execute(db.text('SELECT 1'))


@health_bp.get('/health')
def health():
    request_id = getattr(g, 'request_id', None)
    try:
        check_database()
    except Exception as exc:
        current_app.logger.error('health_check_failed request_id=%s error=%s',
                                 request_id, exc)
        return jsonify(status='error', database='unavailable',
                       request_id=request_id), 503
    return jsonify(
        status='ok', database='ok', request_id=request_id,
        timestamp=datetime.utcnow().isoformat() + 'Z',
    )
