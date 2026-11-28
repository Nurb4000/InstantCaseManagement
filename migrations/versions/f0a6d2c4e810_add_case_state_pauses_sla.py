"""add case_state.pauses_sla for configurable SLA pause states (H4)

Revision ID: f0a6d2c4e810
Revises: c9f1a2b7d4e6
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'f0a6d2c4e810'
down_revision = 'c9f1a2b7d4e6'
branch_labels = None
depends_on = None

_PAUSE_STATES = (
    'Waiting on Customer',
    'Waiting on Vendor',
    'Waiting on Resolution Approval',
)


def upgrade():
    with op.batch_alter_table('case_state', schema=None) as batch_op:
        batch_op.add_column(sa.Column(
            'pauses_sla', sa.Boolean(), nullable=False,
            server_default=sa.text('0')))
    params = {f'name{i}': name for i, name in enumerate(_PAUSE_STATES)}
    placeholders = ', '.join(f':name{i}' for i in range(len(_PAUSE_STATES)))
    statement = sa.text(
        f'UPDATE case_state SET pauses_sla = 1 WHERE name IN ({placeholders})'
    )
    op.get_bind().execute(statement, params)


def downgrade():
    with op.batch_alter_table('case_state', schema=None) as batch_op:
        batch_op.drop_column('pauses_sla')
