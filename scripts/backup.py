#!/usr/bin/env python3
"""M22: consistent SQLite + uploads backup.

Usage::

    DB_PATH=instance/instant_call_center.db \
    UPLOAD_FOLDER=uploads BACKUP_DIR=backups python scripts/backup.py

Uses SQLite's online backup API (safe while the app is running) and archives
uploads alongside the snapshot. Set ``KEEP_BACKUPS`` to prune older snapshots.
"""
import os
import sqlite3
import tarfile
from datetime import datetime


def main():
    os.umask(0o077)
    db_path = os.environ.get('DB_PATH', 'instance/instant_call_center.db')
    upload_dir = os.environ.get('UPLOAD_FOLDER', 'uploads')
    backup_dir = os.environ.get('BACKUP_DIR', 'backups')

    if not os.path.isfile(db_path) or os.path.getsize(db_path) == 0:
        raise SystemExit(f'Database file is missing or empty: {db_path}')
    try:
        source = sqlite3.connect(f'file:{os.path.abspath(db_path)}?mode=ro',
                                 uri=True)
        check = source.execute('PRAGMA quick_check').fetchone()
        if not check or check[0] != 'ok':
            source.close()
            raise SystemExit(f'Database failed integrity check: {db_path}')
        tables = {row[0] for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        core = {'user', 'case', 'alembic_version'}
        if tables & core and not core.issubset(tables):
            source.close()
            missing = ', '.join(sorted(core - tables))
            raise SystemExit(
                f'Database schema is incomplete ({missing}): {db_path}')
    except sqlite3.Error as exc:
        raise SystemExit(f'Cannot open database {db_path}: {exc}')

    os.makedirs(backup_dir, mode=0o700, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    stamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S_%f')
    db_backup = os.path.join(backup_dir, f'instant_call_center_{stamp}.db')
    uploads_backup = os.path.join(backup_dir, f'uploads_{stamp}.tar.gz')
    try:
        with source, sqlite3.connect(db_backup) as target:
            source.backup(target)
        os.chmod(db_backup, 0o600)
        print(f'Database snapshot: {db_backup}')

        with tarfile.open(uploads_backup, 'w:gz') as archive:
            archive.add(upload_dir, arcname='uploads')
        os.chmod(uploads_backup, 0o600)
        print(f'Uploads archive: {uploads_backup}')
    except Exception:
        source.close()
        for path in (db_backup, uploads_backup):
            if os.path.exists(path):
                os.remove(path)
        raise

    raw_keep = os.environ.get('KEEP_BACKUPS', '').strip()
    try:
        keep = max(0, int(raw_keep)) if raw_keep else 0
    except ValueError:
        keep = 0
    if keep > 0:
        snapshots = sorted(
            name for name in os.listdir(backup_dir)
            if name.startswith('instant_call_center_') and name.endswith('.db')
        )[:-keep]
        for name in snapshots:
            os.remove(os.path.join(backup_dir, name))
            pair = os.path.join(backup_dir,
                                name.replace('instant_call_center_', 'uploads_')
                                .replace('.db', '.tar.gz'))
            if os.path.exists(pair):
                os.remove(pair)
        print(f'Kept the newest {keep} snapshot(s)')


if __name__ == '__main__':
    main()
