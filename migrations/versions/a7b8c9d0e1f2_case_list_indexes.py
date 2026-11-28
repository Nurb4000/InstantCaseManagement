"""M24: indexes for hot case-list filters

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op

revision = 'a7b8c9d0e1f2'
down_revision = 'f6a7b8c9d0e1'
branch_labels = None
depends_on = None


_INDEXES = (
    ('ix_case_user_deleted', 'case', ['user_id', 'deleted_at']),
    ('ix_case_group_deleted', 'case', ['assignment_group_id', 'deleted_at']),
    ('ix_case_assignee_deleted', 'case', ['assigned_to_id', 'deleted_at']),
    ('ix_case_deleted_created', 'case', ['deleted_at', 'created_date']),
    ('ix_case_priority_created', 'case', ['priority', 'created_date']),
)


def upgrade():
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns)


def downgrade():
    for name, table, _ in reversed(_INDEXES):
        op.drop_index(name, table_name=table)
