"""add comment.is_system for accurate first-response metrics (M6)

Revision ID: e83f9c1a7d24
Revises: d71c3e9a5b28
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'e83f9c1a7d24'
down_revision = 'd71c3e9a5b28'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('comment', sa.Column(
        'is_system', sa.Boolean(), nullable=False, server_default='0'))
    # Existing workflow comments were distinguishable by their generated text.
    op.execute("UPDATE comment SET is_system = 1 WHERE "
               "content LIKE 'Case %' OR content LIKE 'Bulk %' OR "
               "content LIKE 'State changed%'")


def downgrade():
    op.drop_column('comment', 'is_system')
