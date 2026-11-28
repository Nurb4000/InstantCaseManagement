"""add single-use auth tokens and session version (H9)

Revision ID: 9c1d2e3f4a56
Revises: 6f4a8b2c1d90
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = '9c1d2e3f4a56'
down_revision = '6f4a8b2c1d90'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('user', sa.Column(
        'auth_version', sa.Integer(), nullable=False, server_default='0'))
    op.create_table(
        'auth_token',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('purpose', sa.String(length=32), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False, unique=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('used_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ondelete='CASCADE'),
    )
    op.create_index('ix_auth_token_user_id', 'auth_token', ['user_id'])
    op.create_index('ix_auth_token_purpose', 'auth_token', ['purpose'])
    op.create_index('ix_auth_token_token_hash', 'auth_token', ['token_hash'],
                    unique=True)


def downgrade():
    op.drop_index('ix_auth_token_token_hash', table_name='auth_token')
    op.drop_index('ix_auth_token_purpose', table_name='auth_token')
    op.drop_index('ix_auth_token_user_id', table_name='auth_token')
    op.drop_table('auth_token')
    op.drop_column('user', 'auth_version')
