"""L5: optional malware-scan hook for case attachments.

By default uploads are accepted after extension, size and checksum handling.
Deployments with a scanner can set ``ATTACHMENT_SCAN_COMMAND`` to a command
that accepts a file path; a non-zero exit status rejects the upload. The
command is split with :func:`shlex.split` and invoked without a shell so file
names and user input cannot inject commands.
"""
import logging
import os
import shlex
import subprocess
import tempfile

logger = logging.getLogger(__name__)


def scan_upload(payload, filename):
    """Raise ``ValueError`` when the configured scanner rejects an upload."""
    command = (os.environ.get('ATTACHMENT_SCAN_COMMAND') or '').strip()
    if not command:
        return
    argv = shlex.split(command)
    if not argv:
        return
    with tempfile.NamedTemporaryFile(prefix='case-upload-') as tmp:
        tmp.write(payload)
        tmp.flush()
        try:
            result = subprocess.run(
                argv + [tmp.name], capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.error('Attachment scanner failed for %s: %s', filename, exc)
            raise ValueError('Attachment scanner is unavailable') from exc
    if result.returncode != 0:
        detail = (result.stderr or b'').decode('utf-8', 'replace').strip()[:200]
        logger.warning('Attachment scanner rejected %s: %s', filename, detail)
        raise ValueError('Attachment was rejected by the security scan')
