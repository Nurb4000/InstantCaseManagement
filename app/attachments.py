"""Shared attachment storage used by uploads and inbound-mail replies (L5/L15)."""
import hashlib
import mimetypes
import os
import uuid

from flask import current_app
from werkzeug.utils import secure_filename

from app.attachment_security import scan_upload
from app.models import Attachment

ALLOWED_EXTENSIONS = {
    'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx',
    'txt', 'csv', 'png', 'jpg', 'jpeg', 'gif', 'zip',
}


def allowed_file(filename):
    return ('.' in filename
            and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS)


def save_attachment_payload(case_id, filename, payload, *, uploader_id=None,
                            replaced=None, allowed_extensions=None,
                            scanner=None):
    """Validate, store and stage an :class:`Attachment` row.

    Returns the staged attachment; the caller owns the commit and audit log.
    Raises ``ValueError`` with a user-facing message on invalid uploads.
    """
    allowed = allowed_extensions or ALLOWED_EXTENSIONS
    if ('.' not in filename
            or filename.rsplit('.', 1)[1].lower() not in allowed):
        raise ValueError('File type not allowed')
    original_filename = secure_filename(filename)
    if not original_filename:
        raise ValueError('Invalid filename')
    if not payload:
        raise ValueError('The uploaded file is empty')
    max_bytes = (current_app.config.get('MAX_CONTENT_LENGTH')
                 or 16 * 1024 * 1024)
    if len(payload) > max_bytes:
        raise ValueError(
            f'File is too large (maximum {max_bytes // (1024 * 1024)} MB)')
    (scanner or scan_upload)(payload, original_filename)

    unique_filename = str(uuid.uuid4()) + '_' + original_filename
    filepath = os.path.join(current_app.config['UPLOAD_FOLDER'], unique_filename)
    with open(filepath, 'wb') as handle:
        handle.write(payload)
    content_type = (mimetypes.guess_type(original_filename)[0]
                    or 'application/octet-stream')
    from datetime import datetime
    attachment = Attachment(
        filename=original_filename,
        filepath=filepath,
        case_id=case_id,
        content_type=content_type[:120],
        size_bytes=len(payload),
        checksum_sha256=hashlib.sha256(payload).hexdigest(),
        uploaded_by_id=uploader_id,
        replaces_attachment_id=replaced.id if replaced else None,
    )
    if replaced is not None:
        replaced.deleted_at = datetime.utcnow()
    return attachment
