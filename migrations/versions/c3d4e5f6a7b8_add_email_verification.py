"""add email verification timestamp (M19)

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'c3d4e5f6a7b8'
down_revision = 'b2c3d4e5f6a7'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('user', sa.Column('email_verified_at', sa.DateTime(),
                                    nullable=True))
    # Existing accounts (and accounts created by admins) are already trusted.
    op.execute(sa.text("UPDATE user SET email_verified_at = CURRENT_TIMESTAMP "
                       "WHERE email_verified_at IS NULL"))


def downgrade():
    op.drop_column('user', 'email_verified_at')
