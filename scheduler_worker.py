"""H13: dedicated scheduler process for multi-worker deployments.

Run this once alongside web workers started with ``SCHEDULER_ENABLED=0``::

    SCHEDULER_ENABLED=0 gunicorn -w 4 run:app
    SCHEDULER_ENABLED=1 python scheduler_worker.py

The worker owns SIGTERM/SIGINT itself and shuts the background scheduler down
before exiting; the web app never installs signal handlers.
"""
import os
import signal
import time

from app import create_app


def main():
    os.environ.setdefault('SCHEDULER_ENABLED', '1')
    app = create_app()
    scheduler = getattr(app, 'scheduler', None)
    if scheduler is None:
        raise SystemExit('Scheduler is disabled (SCHEDULER_ENABLED=0)')

    stopping = False

    def _request_stop(signum, frame):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _request_stop)

    app.logger.info('Scheduler worker started: %s',
                    ', '.join(job.id for job in scheduler.get_jobs()))
    try:
        while not stopping:
            time.sleep(1)
    finally:
        scheduler.shutdown(wait=False)
        app.logger.info('Scheduler worker stopped')


if __name__ == '__main__':
    main()
