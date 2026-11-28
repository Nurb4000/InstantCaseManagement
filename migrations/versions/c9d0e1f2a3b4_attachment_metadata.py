"""L5: attachment provenance, integrity metadata and soft deletion

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'c9d0e1f2a3b4'
down_revision = 'b8c9d0e1f2a3'
branch_labels = None
depends_on = None


COLUMNS = (
    ('content_type', sa.String(length=120)),
    ('size_bytes', sa.Integer()),
    ('checksum_sha256', sa.String(length=64)),
    ('uploaded_by_id', sa.Integer()),
    ('deleted_at', sa.DateTime()),
    ('replaces_attachment_id', sa.Integer()),
)


def upgrade():
    # Batch mode recreates the table on SQLite so the new FKs are real
    # constraints, matching the ORM model inspected by test_migrations.
    with op.batch_alter_table('attachment') as batch:
        for name, column_type in COLUMNS:
            batch.add_column(sa.Column(name, column_type, nullable=True))
        batch.create_foreign_key('fk_attachment_uploaded_by', 'user',
                                 ['uploaded_by_id'], ['id'])
        batch.create_foreign_key('fk_attachment_replaces', 'attachment',
                                 ['replaces_attachment_id'], ['id'])
        batch.create_index('ix_attachment_deleted_at', ['deleted_at'])


def downgrade():
    with op.batch_alter_table('attachment') as batch:
        batch.drop_index('ix_attachment_deleted_at')
        batch.drop_constraint('fk_attachment_replaces', type_='foreignkey')
        batch.drop_constraint('fk_attachment_uploaded_by', type_='foreignkey')
        for name, _ in reversed(COLUMNS):
            batch.drop_column(name)
