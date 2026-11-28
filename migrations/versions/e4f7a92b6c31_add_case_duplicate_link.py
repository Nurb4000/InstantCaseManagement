"""link duplicate case overrides and index duplicate candidates (M2)

Revision ID: e4f7a92b6c31
Revises: d8e3a41c95f7
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'e4f7a92b6c31'
down_revision = 'd8e3a41c95f7'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('case', schema=None) as batch_op:
        batch_op.add_column(sa.Column('duplicate_of_id', sa.Integer(),
                                      nullable=True))
        batch_op.create_foreign_key(
            'fk_case_duplicate_of', 'case', ['duplicate_of_id'], ['id'])
        batch_op.create_index('ix_case_duplicate_of_id', ['duplicate_of_id'])
        batch_op.create_index('ix_case_status_created_date',
                              ['status', 'created_date'])


def downgrade():
    with op.batch_alter_table('case', schema=None) as batch_op:
        batch_op.drop_index('ix_case_status_created_date')
        batch_op.drop_index('ix_case_duplicate_of_id')
        batch_op.drop_constraint('fk_case_duplicate_of', type_='foreignkey')
        batch_op.drop_column('duplicate_of_id')
