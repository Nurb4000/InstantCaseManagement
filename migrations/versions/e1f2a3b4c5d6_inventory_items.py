"""N1: simplified inventory items owned by workgroups

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'e1f2a3b4c5d6'
down_revision = 'd0e1f2a3b4c5'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'inventory_item',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('group_id', sa.Integer(), nullable=False),
        sa.Column('location', sa.String(length=120), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('hidden', sa.Boolean(), nullable=False,
                  server_default='0'),
        sa.ForeignKeyConstraint(['group_id'], ['group.id'],
                                ondelete='RESTRICT'),
    )
    op.create_index('ix_inventory_item_name', 'inventory_item',
                    ['name'], unique=True)
    op.create_index('ix_inventory_item_group_id', 'inventory_item',
                    ['group_id'])
    with op.batch_alter_table('case', schema=None) as batch_op:
        batch_op.add_column(sa.Column('inventory_item_id', sa.Integer(),
                                      nullable=True))
        batch_op.create_foreign_key(
            'fk_case_inventory_item', 'inventory_item',
            ['inventory_item_id'], ['id'], ondelete='SET NULL')
        batch_op.create_index('ix_case_inventory_item_id',
                              ['inventory_item_id'])


def downgrade():
    with op.batch_alter_table('case', schema=None) as batch_op:
        batch_op.drop_index('ix_case_inventory_item_id')
        batch_op.drop_constraint('fk_case_inventory_item',
                                 type_='foreignkey')
        batch_op.drop_column('inventory_item_id')
    op.drop_index('ix_inventory_item_group_id', table_name='inventory_item')
    op.drop_index('ix_inventory_item_name', table_name='inventory_item')
    op.drop_table('inventory_item')
