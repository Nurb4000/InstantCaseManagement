"""H15: inbound mail dedupe keys and sender metadata

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'd0e1f2a3b4c5'
down_revision = 'c9d0e1f2a3b4'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('email_log') as batch:
        batch.add_column(sa.Column('message_id', sa.String(length=255),
                                   nullable=True))
        batch.add_column(sa.Column('sender', sa.String(length=320),
                                   nullable=True))
        batch.create_index('ix_email_log_message_id', ['message_id'],
                           unique=True)


def downgrade():
    with op.batch_alter_table('email_log') as batch:
        batch.drop_index('ix_email_log_message_id')
        batch.drop_column('sender')
        batch.drop_column('message_id')
