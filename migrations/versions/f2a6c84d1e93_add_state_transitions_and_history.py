"""add state transition rules and structured state history (M10)

Revision ID: f2a6c84d1e93
Revises: e4f7a92b6c31
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'f2a6c84d1e93'
down_revision = 'e4f7a92b6c31'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'case_state_transition',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('from_state_id', sa.Integer(), nullable=True),
        sa.Column('to_state_id', sa.Integer(), nullable=True),
        sa.Column('allowed_roles', sa.String(length=100), nullable=False,
                  server_default='any'),
        sa.Column('requires_reason', sa.Boolean(), nullable=False,
                  server_default='1'),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('note', sa.String(length=200), nullable=True),
        sa.ForeignKeyConstraint(['from_state_id'], ['case_state.id']),
        sa.ForeignKeyConstraint(['to_state_id'], ['case_state.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'case_state_history',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('case_id', sa.Integer(), nullable=False),
        sa.Column('from_state_id', sa.Integer(), nullable=True),
        sa.Column('to_state_id', sa.Integer(), nullable=True),
        sa.Column('from_state_name', sa.String(length=100), nullable=True),
        sa.Column('to_state_name', sa.String(length=100), nullable=True),
        sa.Column('actor_id', sa.Integer(), nullable=True),
        sa.Column('actor_name', sa.String(length=80), nullable=True),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('timestamp', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['actor_id'], ['user.id']),
        sa.ForeignKeyConstraint(['case_id'], ['case.id']),
        sa.ForeignKeyConstraint(['from_state_id'], ['case_state.id']),
        sa.ForeignKeyConstraint(['to_state_id'], ['case_state.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_case_state_history_timestamp', 'case_state_history',
                    ['timestamp'])


def downgrade():
    op.drop_index('ix_case_state_history_timestamp', 'case_state_history')
    op.drop_table('case_state_history')
    op.drop_table('case_state_transition')
