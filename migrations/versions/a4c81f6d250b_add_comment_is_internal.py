"""add comment is_internal (M11)

Revision ID: a4c81f6d250b
Revises: 6d3a91b72c40
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'a4c81f6d250b'
down_revision = '6d3a91b72c40'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('comment', sa.Column(
        'is_internal', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table('comment', schema=None) as batch_op:
        batch_op.drop_column('is_internal')
