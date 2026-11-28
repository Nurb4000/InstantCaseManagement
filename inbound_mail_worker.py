"""H15: dedicated inbound-mail poller for multi-worker deployments.

Run this once alongside web workers::

    INBOUND_MAIL_ENABLED=1 python inbound_mail_worker.py

The worker owns its app context and signal handling; web processes never poll.
Set ``SCHEDULER_ENABLED=0`` and ``INIT_DB_ON_START=0`` if the release step owns
migrations and the separate scheduler worker owns jobs.
"""
import os
import signal
import time

from app import create_app, db
from app.inbound_mail import is_enabled, poll_interval, poll_once


def main():
    os.environ.setdefault('INBOUND_MAIL_ENABLED', '1')
    os.environ.setdefault('SCHEDULER_ENABLED', '0')
    os.environ.setdefault('INIT_DB_ON_START', '0')
    if not is_enabled():
        raise SystemExit('Inbound mail is disabled (INBOUND_MAIL_ENABLED=0)')
    app = create_app()

    stopping = False

    def _request_stop(signum, frame):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _request_stop)

    app.logger.info('Inbound mail worker started (interval=%ss)',
                    poll_interval())
    try:
        while not stopping:
            with app.app_context():
                try:
                    poll_once()
                except Exception:
                    app.logger.exception('Inbound mail poll failed')
                finally:
                    db.session.remove()
            for _ in range(poll_interval()):
                if stopping:
                    break
                time.sleep(1)
    finally:
        app.logger.info('Inbound mail worker stopped')


if __name__ == '__main__':
    main()
