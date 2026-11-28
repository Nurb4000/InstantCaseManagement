"""add audit log retention days to org settings (M7)

Revision ID: a9c3e7b51d42
Revises: f2a6c84d1e93
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'a9c3e7b51d42'
down_revision = 'f2a6c84d1e93'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('org_setting', sa.Column(
        'audit_retention_days', sa.Integer(), nullable=False,
        server_default='365'))


def downgrade():
    op.drop_column('org_setting', 'audit_retention_days')
