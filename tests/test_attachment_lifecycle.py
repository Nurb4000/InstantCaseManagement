"""L5 — attachment metadata, soft deletion, replacement and retention cleanup."""
import hashlib
import io
import os
from datetime import datetime, timedelta

from app import db
from app import attachments as attachment_store
from app.models import Attachment, AuditLog, Case, User
from app.routes import cases as case_routes


def _case(app):
    with app.app_context():
        user = User.query.filter_by(username='staffadmin').one()
        case = Case(title='Attachment case', description='d', user_id=user.id)
        db.session.add(case)
        db.session.commit()
        return case.id


def _upload(staff_client, case_id, name='notes.txt', data=b'hello attachment',
            replace_id=None):
    form = {'file': (io.BytesIO(data), name)}
    if replace_id is not None:
        form['replace_attachment_id'] = str(replace_id)
    return staff_client.post(f'/upload_attachment/{case_id}', data=form,
                             content_type='multipart/form-data',
                             follow_redirects=True)


def test_upload_stores_metadata_and_downloads(staff_client, app, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    cid = _case(app)
    response = _upload(staff_client, cid)
    assert 'File uploaded successfully' in response.get_data(as_text=True)
    with app.app_context():
        attachment = Attachment.query.one()
        assert attachment.size_bytes == len(b'hello attachment')
        assert attachment.checksum_sha256 == hashlib.sha256(
            b'hello attachment').hexdigest()
        assert attachment.content_type == 'text/plain'
        assert attachment.uploaded_by_id is not None
        assert os.path.exists(attachment.filepath)
        downloaded = staff_client.get(f'/download/{attachment.id}')
        assert downloaded.status_code == 200
        assert downloaded.get_data() == b'hello attachment'
        assert AuditLog.query.filter_by(
            action='case_attachment_upload').count() == 1


def test_remove_is_soft_until_retention(staff_client, app, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    cid = _case(app)
    _upload(staff_client, cid)
    with app.app_context():
        attachment = Attachment.query.one()
        path = attachment.filepath

    response = staff_client.post(
        f'/case/{cid}/attachment/{attachment.id}/delete',
        follow_redirects=True)
    assert 'Attachment removed' in response.get_data(as_text=True)
    with app.app_context():
        attachment = Attachment.query.one()
        assert attachment.deleted_at is not None
        assert os.path.exists(attachment.filepath)
        body = staff_client.get(f'/case/{cid}').get_data(as_text=True)
        assert attachment.filename not in body
        denied = staff_client.get(f'/download/{attachment.id}', follow_redirects=True)
        assert 'has been removed' in denied.get_data(as_text=True)
        # Backdate beyond the 30-day default retention, then purge.
        attachment.deleted_at = datetime.utcnow() - timedelta(days=366)
        db.session.commit()
        cleaned = case_routes.purge_deleted_attachments()
        assert cleaned == 1
        assert Attachment.query.count() == 0
    assert not os.path.exists(path)


def test_replace_soft_deletes_old_and_links_new(staff_client, app, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    cid = _case(app)
    _upload(staff_client, cid, name='old.txt', data=b'old')
    with app.app_context():
        old = Attachment.query.one()
        old_id = old.id

    response = _upload(staff_client, cid, name='new.txt', data=b'new',
                       replace_id=old_id)
    assert 'File replaced successfully' in response.get_data(as_text=True)
    with app.app_context():
        old = Attachment.query.get(old_id)
        new = Attachment.query.filter_by(filename='new.txt').one()
        assert old.deleted_at is not None
        assert new.replaces_attachment_id == old_id
        assert AuditLog.query.filter_by(
            action='case_attachment_replace').count() == 1


def test_scanner_and_size_limits_reject_uploads(staff_client, app, tmp_path,
                                                monkeypatch):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    app.config['MAX_CONTENT_LENGTH'] = 8
    cid = _case(app)
    response = _upload(staff_client, cid, data=b'too many bytes')
    assert response.status_code == 413
    with app.app_context():
        assert Attachment.query.count() == 0

    app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024

    def reject(payload, filename):
        raise ValueError('Attachment was rejected by the security scan')

    monkeypatch.setattr(attachment_store, 'scan_upload', reject)
    response = _upload(staff_client, cid, data=b'infected')
    assert 'security scan' in response.get_data(as_text=True)
    with app.app_context():
        assert Attachment.query.count() == 0
