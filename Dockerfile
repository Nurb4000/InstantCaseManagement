FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt

# Durable state lives in /data (SQLite DB, uploads and backups). The container
# runs as a non-root user; Compose mounts a named volume there.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data/uploads /data/backups \
    && chown -R appuser:appuser /app /data

COPY --chown=appuser:appuser . .

USER appuser

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=3); sys.exit(0 if r.status == 200 else 1)"

# WEB_CONCURRENCY (set by Compose) controls worker count. The scheduler and
# inbound-mail poller are separate services, so web workers never own either.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--timeout", "60", \
     "--access-logfile", "-", "--error-logfile", "-", "run:app"]
