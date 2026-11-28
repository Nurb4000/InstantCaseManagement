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
    db_path = os.environ.get('DB_PATH', 'instance/instant_call_center.db')
    upload_dir = os.environ.get('UPLOAD_FOLDER', 'uploads')
    backup_dir = os.environ.get('BACKUP_DIR', 'backups')
    os.makedirs(backup_dir, exist_ok=True)

    stamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    db_backup = os.path.join(backup_dir, f'instant_call_center_{stamp}.db')
    with sqlite3.connect(db_path) as source, sqlite3.connect(db_backup) as target:
        source.backup(target)
    print(f'Database snapshot: {db_backup}')

    uploads_backup = os.path.join(backup_dir, f'uploads_{stamp}.tar.gz')
    with tarfile.open(uploads_backup, 'w:gz') as archive:
        archive.add(upload_dir, arcname='uploads')
    print(f'Uploads archive: {uploads_backup}')

    try:
        keep = max(1, int(os.environ.get('KEEP_BACKUPS', '0')))
    except ValueError:
        keep = 0
    if keep:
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
