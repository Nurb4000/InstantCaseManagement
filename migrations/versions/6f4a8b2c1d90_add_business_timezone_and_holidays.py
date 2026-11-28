"""add business timezone and holidays (M12)

Revision ID: 6f4a8b2c1d90
Revises: e83f9c1a7d24
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = '6f4a8b2c1d90'
down_revision = 'e83f9c1a7d24'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('group', sa.Column(
        'business_timezone', sa.String(length=64), nullable=False,
        server_default='UTC'))
    op.add_column('org_setting', sa.Column(
        'business_timezone', sa.String(length=64), nullable=False,
        server_default='UTC'))
    op.create_table(
        'holiday',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('date', sa.Date(), nullable=False),
        sa.Column('label', sa.String(length=100), nullable=False,
                  server_default=''),
        sa.Column('group_id', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['group_id'], ['group.id'], ondelete='SET NULL'),
    )
    op.create_index('ix_holiday_date', 'holiday', ['date'])
    op.create_index('ix_holiday_group_id', 'holiday', ['group_id'])


def downgrade():
    op.drop_index('ix_holiday_group_id', table_name='holiday')
    op.drop_index('ix_holiday_date', table_name='holiday')
    op.drop_table('holiday')
    op.drop_column('org_setting', 'business_timezone')
    op.drop_column('group', 'business_timezone')
