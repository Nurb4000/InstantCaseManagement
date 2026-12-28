"""Roadmap features: API tokens, webhooks, review queue, views, tags, SLA extras

Revision ID: f9e8d7c6b5a4
Revises: e1f2a3b4c5d6
Create Date: 2026-12-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'f9e8d7c6b5a4'
down_revision = 'e1f2a3b4c5d6'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('user', sa.Column('theme', sa.String(20), nullable=False,
                                    server_default='dark'))
    op.add_column('user', sa.Column('timezone', sa.String(64), nullable=True))
    op.add_column('case', sa.Column('reply_token', sa.String(64), nullable=True))
    op.add_column('case', sa.Column('service_tier', sa.String(50), nullable=True))
    op.add_column('case', sa.Column('sla_pause_reason', sa.Text(), nullable=True))
    op.add_column('routing_rule', sa.Column('strategy', sa.String(20), nullable=False,
                                            server_default='fixed'))
    op.add_column('routing_rule', sa.Column('last_assigned_id', sa.Integer(), nullable=True))
    op.add_column('sla_event', sa.Column('cycle_started_at', sa.DateTime(), nullable=True))
    op.add_column('ola_event', sa.Column('cycle_started_at', sa.DateTime(), nullable=True))
    op.create_index('ix_case_reply_token', 'case', ['reply_token'], unique=True)
    op.create_index('uq_sla_event_threshold_cycle', 'sla_event',
                    ['case_id', 'event_type', 'cycle_started_at'], unique=True)
    op.create_index('uq_ola_event_threshold_cycle', 'ola_event',
                    ['case_id', 'event_type', 'cycle_started_at'], unique=True)

    op.create_table(
        'tag',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(80), nullable=False, unique=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'case_tags',
        sa.Column('case_id', sa.Integer(), sa.ForeignKey('case.id', ondelete='CASCADE'),
                  primary_key=True),
        sa.Column('tag_id', sa.Integer(), sa.ForeignKey('tag.id', ondelete='CASCADE'),
                  primary_key=True),
    )
    op.create_table(
        'api_token',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('token_hash', sa.String(64), nullable=False, unique=True),
        sa.Column('prefix', sa.String(12), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('last_used_at', sa.DateTime(), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_api_token_user_id', 'api_token', ['user_id'])
    op.create_table(
        'webhook',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('url', sa.String(500), nullable=False),
        sa.Column('secret', sa.String(200), nullable=False, server_default=''),
        sa.Column('events', sa.String(500), nullable=False, server_default='*'),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('1')),
        sa.Column('created_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('last_called_at', sa.DateTime(), nullable=True),
        sa.Column('last_status', sa.String(120), nullable=True),
    )
    op.create_table(
        'inbound_review',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('message_id', sa.String(255), nullable=False, unique=True),
        sa.Column('sender', sa.String(320), nullable=True),
        sa.Column('subject', sa.String(300), nullable=False, server_default=''),
        sa.Column('body', sa.Text(), nullable=False, server_default=''),
        sa.Column('status', sa.String(20), nullable=False, server_default='pending'),
        sa.Column('case_id', sa.Integer(), sa.ForeignKey('case.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_inbound_review_status', 'inbound_review', ['status'])
    op.create_table(
        'saved_view',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('query_string', sa.Text(), nullable=False, server_default=''),
        sa.Column('is_shared', sa.Boolean(), nullable=False, server_default=sa.text('0')),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_saved_view_user_id', 'saved_view', ['user_id'])
    op.create_table(
        'sla_policy',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('case_type', sa.String(100), nullable=True),
        sa.Column('priority', sa.String(4), nullable=True),
        sa.Column('service_tier', sa.String(50), nullable=True),
        sa.Column('customer_email', sa.String(320), nullable=True),
        sa.Column('hours', sa.Float(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('1')),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'escalation_rule',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('threshold_pct', sa.Float(), nullable=False, server_default='100'),
        sa.Column('recipient_role', sa.String(20), nullable=False,
                  server_default='group_manager'),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('1')),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'case_clock',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('case_id', sa.Integer(), sa.ForeignKey('case.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('target_hours', sa.Float(), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('paused_at', sa.DateTime(), nullable=True),
        sa.Column('paused_seconds', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('stopped_at', sa.DateTime(), nullable=True),
        sa.Column('created_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=True),
    )
    op.create_index('ix_case_clock_case_id', 'case_clock', ['case_id'])
    op.create_table(
        'case_watcher',
        sa.Column('case_id', sa.Integer(), sa.ForeignKey('case.id', ondelete='CASCADE'),
                  primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id', ondelete='CASCADE'),
                  primary_key=True),
    )
    op.create_table(
        'scheduled_report',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('recipient', sa.String(320), nullable=False),
        sa.Column('filters', sa.Text(), nullable=False, server_default=''),
        sa.Column('frequency', sa.String(20), nullable=False, server_default='daily'),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('1')),
        sa.Column('last_sent_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('created_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=True),
    )


def downgrade():
    op.drop_table('scheduled_report')
    op.drop_table('case_watcher')
    op.drop_index('ix_case_clock_case_id', table_name='case_clock')
    op.drop_table('case_clock')
    op.drop_table('escalation_rule')
    op.drop_table('sla_policy')
    op.drop_index('ix_saved_view_user_id', table_name='saved_view')
    op.drop_table('saved_view')
    op.drop_index('ix_inbound_review_status', table_name='inbound_review')
    op.drop_table('inbound_review')
    op.drop_table('webhook')
    op.drop_index('ix_api_token_user_id', table_name='api_token')
    op.drop_table('api_token')
    op.drop_table('case_tags')
    op.drop_table('tag')
    op.drop_index('uq_ola_event_threshold_cycle', table_name='ola_event')
    op.drop_index('uq_sla_event_threshold_cycle', table_name='sla_event')
    op.drop_index('ix_case_reply_token', table_name='case')
    op.drop_column('ola_event', 'cycle_started_at')
    op.drop_column('sla_event', 'cycle_started_at')
    op.drop_column('routing_rule', 'last_assigned_id')
    op.drop_column('routing_rule', 'strategy')
    op.drop_column('case', 'sla_pause_reason')
    op.drop_column('case', 'service_tier')
    op.drop_column('case', 'reply_token')
    op.drop_column('user', 'timezone')
    op.drop_column('user', 'theme')
