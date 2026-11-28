"""add routing rules and case.routing_rule_id (H6)

Revision ID: c5d7e91a2b04
Revises: b7e92c4d18f6
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'c5d7e91a2b04'
down_revision = 'b7e92c4d18f6'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'routing_rule',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('case_type', sa.String(length=100), nullable=True),
        sa.Column('category', sa.String(length=100), nullable=True),
        sa.Column('priority', sa.String(length=4), nullable=True),
        sa.Column('submitter_id', sa.Integer(), nullable=True),
        sa.Column('group_id', sa.Integer(), nullable=True),
        sa.Column('assignee_id', sa.Integer(), nullable=True),
        sa.Column('precedence', sa.Integer(), nullable=False,
                  server_default='100'),
        sa.Column('enabled', sa.Boolean(), nullable=False,
                  server_default='1'),
        sa.ForeignKeyConstraint(['assignee_id'], ['user.id']),
        sa.ForeignKeyConstraint(['group_id'], ['group.id']),
        sa.ForeignKeyConstraint(['submitter_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name'),
    )
    with op.batch_alter_table('case', schema=None) as batch_op:
        batch_op.add_column(sa.Column('routing_rule_id', sa.Integer(),
                                      nullable=True))
        batch_op.create_foreign_key('fk_case_routing_rule', 'routing_rule',
                                    ['routing_rule_id'], ['id'])


def downgrade():
    with op.batch_alter_table('case', schema=None) as batch_op:
        batch_op.drop_constraint('fk_case_routing_rule', type_='foreignkey')
        batch_op.drop_column('routing_rule_id')
    op.drop_table('routing_rule')
