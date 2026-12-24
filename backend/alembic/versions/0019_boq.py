"""M25: boq_documents and boq_items (preliminary bill of quantities).

Revision ID: 0019_boq
Revises: 0018_hydraulic_imports
Create Date: 2026-12-23
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = '0019_boq'
down_revision: str | None = '0018_hydraulic_imports'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table('boq_documents',
    sa.Column('project_id', sa.Uuid(), nullable=False),
    sa.Column('design_record_id', sa.Uuid(), nullable=False),
    sa.Column('design_revision', sa.Integer(), nullable=False),
    sa.Column('template_version', sa.String(length=40), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('parameters', JSONB, nullable=False),
    sa.Column('rates', JSONB, nullable=False),
    sa.Column('status', sa.String(length=30), nullable=False),
    sa.Column('revision', sa.Integer(), nullable=False),
    sa.Column('history', JSONB, nullable=False),
    sa.Column('created_by_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('reviewed_by_id', sa.Uuid(), nullable=True),
    sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('review_notes', sa.Text(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['created_by_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['design_record_id'], ['design_records.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['reviewed_by_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_boq_documents_design_record_id'), 'boq_documents',
                    ['design_record_id'], unique=False)
    op.create_index(op.f('ix_boq_documents_project_id'), 'boq_documents', ['project_id'],
                    unique=False)
    op.create_index(op.f('ix_boq_documents_status'), 'boq_documents', ['status'], unique=False)
    op.create_table('boq_items',
    sa.Column('document_id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=20), nullable=False),
    sa.Column('category', sa.String(length=40), nullable=False),
    sa.Column('description', sa.String(length=400), nullable=False),
    sa.Column('unit', sa.String(length=30), nullable=False),
    sa.Column('formula', sa.Text(), nullable=True),
    sa.Column('computed_quantity', sa.Float(), nullable=True),
    sa.Column('quantity', sa.Float(), nullable=True),
    sa.Column('status', sa.String(length=30), nullable=False),
    sa.Column('source', sa.String(length=20), nullable=False),
    sa.Column('inputs_used', JSONB, nullable=False),
    sa.Column('missing', JSONB, nullable=False),
    sa.Column('flags', JSONB, nullable=False),
    sa.Column('assumptions', JSONB, nullable=False),
    sa.Column('override', JSONB, nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['document_id'], ['boq_documents.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('document_id', 'code')
    )
    op.create_index(op.f('ix_boq_items_document_id'), 'boq_items', ['document_id'],
                    unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_boq_items_document_id'), table_name='boq_items')
    op.drop_table('boq_items')
    op.drop_index(op.f('ix_boq_documents_status'), table_name='boq_documents')
    op.drop_index(op.f('ix_boq_documents_project_id'), table_name='boq_documents')
    op.drop_index(op.f('ix_boq_documents_design_record_id'), table_name='boq_documents')
    op.drop_table('boq_documents')
