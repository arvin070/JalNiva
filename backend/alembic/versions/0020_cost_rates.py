"""M26: rate schedules, rate items, regional adjustments, cost estimates and runs.

Revision ID: 0020_cost_rates
Revises: 0019_boq
Create Date: 2026-12-23
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = '0020_cost_rates'
down_revision: str | None = '0019_boq'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _users(*cols):
    return [sa.ForeignKeyConstraint([c], ['users.id'], ondelete='SET NULL') for c in cols]


def upgrade() -> None:
    op.create_table('rate_schedules',
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('series', sa.String(length=200), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('schedule_type', sa.String(length=30), nullable=False),
    sa.Column('authority', sa.String(length=200), nullable=False),
    sa.Column('region', sa.String(length=120), nullable=False),
    sa.Column('reference', sa.String(length=300), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('effective_from', sa.Date(), nullable=False),
    sa.Column('effective_to', sa.Date(), nullable=True),
    sa.Column('source', JSONB, nullable=False),
    sa.Column('status', sa.String(length=30), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('history', JSONB, nullable=False),
    sa.Column('created_by_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('verified_by_id', sa.Uuid(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('verification_notes', sa.Text(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
    *_users('created_by_id', 'verified_by_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'series', 'version')
    )
    for c in ('organization_id', 'series', 'schedule_type', 'status'):
        op.create_index(op.f(f'ix_rate_schedules_{c}'), 'rate_schedules', [c], unique=False)
    op.create_table('rate_items',
    sa.Column('schedule_id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=60), nullable=False),
    sa.Column('description', sa.String(length=500), nullable=False),
    sa.Column('category', sa.String(length=30), nullable=False),
    sa.Column('unit', sa.String(length=30), nullable=False),
    sa.Column('unit_qty', sa.Float(), nullable=False),
    sa.Column('rate', sa.Float(), nullable=False),
    sa.Column('includes', JSONB, nullable=False),
    sa.Column('source_ref', sa.String(length=300), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('history', JSONB, nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['schedule_id'], ['rate_schedules.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('schedule_id', 'code')
    )
    op.create_index(op.f('ix_rate_items_schedule_id'), 'rate_items', ['schedule_id'],
                    unique=False)
    op.create_table('rate_adjustments',
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('target_region', sa.String(length=120), nullable=False),
    sa.Column('base_region', sa.String(length=120), nullable=True),
    sa.Column('category', sa.String(length=30), nullable=True),
    sa.Column('schedule_type', sa.String(length=30), nullable=True),
    sa.Column('factor', sa.Float(), nullable=False),
    sa.Column('effective_from', sa.Date(), nullable=False),
    sa.Column('effective_to', sa.Date(), nullable=True),
    sa.Column('source', sa.String(length=300), nullable=False),
    sa.Column('status', sa.String(length=30), nullable=False),
    sa.Column('created_by_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('verified_by_id', sa.Uuid(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
    *_users('created_by_id', 'verified_by_id'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_rate_adjustments_organization_id'), 'rate_adjustments',
                    ['organization_id'], unique=False)
    op.create_index(op.f('ix_rate_adjustments_target_region'), 'rate_adjustments',
                    ['target_region'], unique=False)
    op.create_table('cost_estimates',
    sa.Column('project_id', sa.Uuid(), nullable=False),
    sa.Column('boq_document_id', sa.Uuid(), nullable=False),
    sa.Column('boq_revision', sa.Integer(), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('region', sa.String(length=120), nullable=False),
    sa.Column('price_date', sa.Date(), nullable=False),
    sa.Column('mappings', JSONB, nullable=False),
    sa.Column('land', JSONB, nullable=False),
    sa.Column('parameters', JSONB, nullable=False),
    sa.Column('result', JSONB, nullable=False),
    sa.Column('calculation_run', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=30), nullable=False),
    sa.Column('created_by_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('reviewed_by_id', sa.Uuid(), nullable=True),
    sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('review_notes', sa.Text(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['boq_document_id'], ['boq_documents.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
    *_users('created_by_id', 'reviewed_by_id'),
    sa.PrimaryKeyConstraint('id')
    )
    for c in ('boq_document_id', 'project_id', 'status'):
        op.create_index(op.f(f'ix_cost_estimates_{c}'), 'cost_estimates', [c], unique=False)
    op.create_table('cost_calculations',
    sa.Column('estimate_id', sa.Uuid(), nullable=False),
    sa.Column('run', sa.Integer(), nullable=False),
    sa.Column('reason', sa.String(length=200), nullable=False),
    sa.Column('inputs', JSONB, nullable=False),
    sa.Column('result', JSONB, nullable=False),
    sa.Column('created_by_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['estimate_id'], ['cost_estimates.id'], ondelete='CASCADE'),
    *_users('created_by_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('estimate_id', 'run')
    )
    op.create_index(op.f('ix_cost_calculations_estimate_id'), 'cost_calculations',
                    ['estimate_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_cost_calculations_estimate_id'), table_name='cost_calculations')
    op.drop_table('cost_calculations')
    for c in ('boq_document_id', 'project_id', 'status'):
        op.drop_index(op.f(f'ix_cost_estimates_{c}'), table_name='cost_estimates')
    op.drop_table('cost_estimates')
    op.drop_index(op.f('ix_rate_adjustments_target_region'), table_name='rate_adjustments')
    op.drop_index(op.f('ix_rate_adjustments_organization_id'), table_name='rate_adjustments')
    op.drop_table('rate_adjustments')
    op.drop_index(op.f('ix_rate_items_schedule_id'), table_name='rate_items')
    op.drop_table('rate_items')
    for c in ('organization_id', 'series', 'schedule_type', 'status'):
        op.drop_index(op.f(f'ix_rate_schedules_{c}'), table_name='rate_schedules')
    op.drop_table('rate_schedules')
