"""email delivery status and admin-editable templates (M18/L6)

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'f6a7b8c9d0e1'
down_revision = 'e5f6a7b8c9d0'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('email_log', sa.Column('status', sa.String(length=20),
                                         nullable=True, server_default='sent'))
    op.add_column('email_log', sa.Column('error', sa.String(length=200),
                                         nullable=True))
    op.create_index('ix_email_log_status', 'email_log', ['status'])
    op.create_table(
        'email_template',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(length=80), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_email_template_name', 'email_template', ['name'],
                    unique=True)


def downgrade():
    op.drop_index('ix_email_template_name', table_name='email_template')
    op.drop_table('email_template')
    op.drop_index('ix_email_log_status', table_name='email_log')
    op.drop_column('email_log', 'error')
    op.drop_column('email_log', 'status')
