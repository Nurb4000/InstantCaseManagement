"""add user offboarding flags (M13)

Revision ID: d71c3e9a5b28
Revises: c7e1b4a90d62
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'd71c3e9a5b28'
down_revision = 'c7e1b4a90d62'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('user', sa.Column(
        'is_active', sa.Boolean(), nullable=False, server_default='1'))
    op.create_index('ix_user_is_active', 'user', ['is_active'], unique=False)
    op.add_column('user', sa.Column('disabled_at', sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column('user', 'disabled_at')
    op.drop_index('ix_user_is_active', table_name='user')
    op.drop_column('user', 'is_active')
