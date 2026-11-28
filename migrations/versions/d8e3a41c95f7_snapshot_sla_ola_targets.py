"""snapshot SLA/OLA targets per case (M1)

Revision ID: d8e3a41c95f7
Revises: c5d7e91a2b04
Create Date: 2026-11-28 00:00:00.000000

"""
from datetime import datetime

from alembic import op
import sqlalchemy as sa

revision = 'd8e3a41c95f7'
down_revision = 'c5d7e91a2b04'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('case', schema=None) as batch_op:
        batch_op.add_column(sa.Column('sla_target_hours_snapshot', sa.Float(),
                                      nullable=True))
        batch_op.add_column(sa.Column('ola_target_hours_snapshot', sa.Float(),
                                      nullable=True))
        batch_op.add_column(sa.Column('target_set_at', sa.DateTime(),
                                      nullable=True))

    # Backfill existing cases with the currently configured targets, so old
    # data behaves exactly as before until a timer is explicitly restarted.
    bind = op.get_bind()
    meta = sa.MetaData()
    cases = sa.Table('case', meta, autoload_with=bind)
    types = sa.Table('case_type', meta, autoload_with=bind)
    groups = sa.Table('group', meta, autoload_with=bind)
    now = datetime.utcnow()
    for row in bind.execute(sa.select(cases.c.id, cases.c.case_type,
                                      cases.c.assignment_group_id)):
        sla = bind.execute(
            sa.select(types.c.sla_hours).where(types.c.name == row.case_type)
        ).scalar()
        ola = bind.execute(
            sa.select(groups.c.ola_hours).where(groups.c.id == row.assignment_group_id)
        ).scalar()
        bind.execute(cases.update().where(cases.c.id == row.id).values(
            sla_target_hours_snapshot=sla or 0,
            ola_target_hours_snapshot=ola,
            target_set_at=now,
        ))


def downgrade():
    with op.batch_alter_table('case', schema=None) as batch_op:
        batch_op.drop_column('target_set_at')
        batch_op.drop_column('ola_target_hours_snapshot')
        batch_op.drop_column('sla_target_hours_snapshot')
