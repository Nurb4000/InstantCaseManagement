"""auth hardening: TOTP replay guard and server-side CAPTCHA challenges (M20)

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'd4e5f6a7b8c9'
down_revision = 'c3d4e5f6a7b8'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('user', sa.Column('totp_last_step', sa.Integer(),
                                    nullable=True))
    op.create_table(
        'captcha_challenge',
        sa.Column('id', sa.String(length=48), primary_key=True),
        sa.Column('question', sa.String(length=64), nullable=False),
        sa.Column('answer_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('used_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_captcha_challenge_created_at', 'captcha_challenge',
                    ['created_at'])


def downgrade():
    op.drop_index('ix_captcha_challenge_created_at', table_name='captcha_challenge')
    op.drop_table('captcha_challenge')
    op.drop_column('user', 'totp_last_step')
