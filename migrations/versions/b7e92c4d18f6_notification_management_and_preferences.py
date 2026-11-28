"""notification management and preferences (M3)

Revision ID: b7e92c4d18f6
Revises: a4c81f6d250b
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'b7e92c4d18f6'
down_revision = 'a4c81f6d250b'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('notification', schema=None) as batch_op:
        batch_op.add_column(sa.Column('read_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('archived_at', sa.DateTime(), nullable=True))
        batch_op.create_index('ix_notification_archived_at', ['archived_at'],
                              unique=False)
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column(
            'notify_in_app', sa.Boolean(), nullable=False,
            server_default=sa.true()))
        batch_op.add_column(sa.Column(
            'notify_email', sa.Boolean(), nullable=False,
            server_default=sa.true()))
        batch_op.add_column(sa.Column('notify_events', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_column('notify_events')
        batch_op.drop_column('notify_email')
        batch_op.drop_column('notify_in_app')
    with op.batch_alter_table('notification', schema=None) as batch_op:
        batch_op.drop_index('ix_notification_archived_at')
        batch_op.drop_column('archived_at')
        batch_op.drop_column('read_at')
