"""Shared timer-cycle helpers for SLA and OLA events.

Threshold events are scoped to the current timer cycle and carry the cycle
start time. A unique index on the event tables stops two workers from inserting
the same milestone twice.
"""
from sqlalchemy.exc import IntegrityError

from app import db


def cycle_has_event(model, case_id, event_type, started_at):
    query = model.query.filter_by(case_id=case_id, event_type=event_type)
    if started_at is not None:
        query = query.filter(model.timestamp >= started_at)
    return bool(query.first())


def log_event_once(model, *, cycle_started_at=None, **values):
    """Insert one event and return False if a duplicate milestone already exists."""
    event = model(cycle_started_at=cycle_started_at, **values)
    if cycle_started_at is None:
        db.session.add(event)
        db.session.commit()
        return True
    try:
        with db.session.begin_nested():
            db.session.add(event)
            db.session.flush()
        db.session.commit()
        return True
    except IntegrityError:
        return False
