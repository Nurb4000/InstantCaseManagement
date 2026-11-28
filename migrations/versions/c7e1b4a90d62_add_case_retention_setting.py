"""add deleted-case retention days to org settings (M8)

Revision ID: c7e1b4a90d62
Revises: a9c3e7b51d42
Create Date: 2026-11-28 00:00:00.000000

"""
import os

from alembic import op
import sqlalchemy as sa

revision = 'c7e1b4a90d62'
down_revision = 'a9c3e7b51d42'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('org_setting', sa.Column(
        'case_retention_days', sa.Integer(), nullable=False,
        server_default='365'))
    # M8: carry over an existing CASE_RETENTION_DAYS deployment setting once;
    # afterwards the stored policy is authoritative and editable in the UI.
    try:
        days = int(os.environ.get('CASE_RETENTION_DAYS', '365'))
    except (TypeError, ValueError):
        days = 365
    if days > 0:
        op.execute(f'UPDATE org_setting SET case_retention_days = {days}')


def downgrade():
    op.drop_column('org_setting', 'case_retention_days')
