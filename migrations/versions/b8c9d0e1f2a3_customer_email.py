"""L4: validated customer-email recipient for on-behalf cases

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'b8c9d0e1f2a3'
down_revision = 'a7b8c9d0e1f2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('case', sa.Column('submitted_for_email',
                                    sa.String(length=320), nullable=True))


def downgrade():
    op.drop_column('case', 'submitted_for_email')
