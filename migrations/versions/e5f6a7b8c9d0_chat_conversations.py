"""server-side per-user chat conversations (M15)

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'e5f6a7b8c9d0'
down_revision = 'd4e5f6a7b8c9'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'chat_conversation',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'),
                  nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('messages', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_chat_conversation_user_id', 'chat_conversation',
                    ['user_id'])
    op.create_index('ix_chat_conversation_created_at', 'chat_conversation',
                    ['created_at'])


def downgrade():
    op.drop_index('ix_chat_conversation_created_at',
                  table_name='chat_conversation')
    op.drop_index('ix_chat_conversation_user_id',
                  table_name='chat_conversation')
    op.drop_table('chat_conversation')
