"""M22: hydraulic_imports (specialist simulation results with provenance and review).

Revision ID: 0018_hydraulic_imports
Revises: 0017_design
Create Date: 2026-12-23
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = '0018_hydraulic_imports'
down_revision: str | None = '0017_design'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('hydraulic_imports',
    sa.Column('project_id', sa.Uuid(), nullable=False),
    sa.Column('candidate_site_id', sa.Uuid(), nullable=True),
    sa.Column('software', sa.String(length=120), nullable=False),
    sa.Column('software_version', sa.String(length=60), nullable=True),
    sa.Column('modeller', sa.String(length=200), nullable=False),
    sa.Column('scenario_name', sa.String(length=200), nullable=False),
    sa.Column('result_type', sa.String(length=40), nullable=False),
    sa.Column('validation_statement', sa.Text(), nullable=False),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('imported_by_id', sa.Uuid(), nullable=True),
    sa.Column('imported_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('reviewed_by_id', sa.Uuid(), nullable=True),
    sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('review_notes', sa.Text(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['candidate_site_id'], ['candidate_sites.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['imported_by_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['reviewed_by_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_hydraulic_imports_candidate_site_id'), 'hydraulic_imports',
                    ['candidate_site_id'], unique=False)
    op.create_index(op.f('ix_hydraulic_imports_project_id'), 'hydraulic_imports',
                    ['project_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_hydraulic_imports_project_id'), table_name='hydraulic_imports')
    op.drop_index(op.f('ix_hydraulic_imports_candidate_site_id'),
                  table_name='hydraulic_imports')
    op.drop_table('hydraulic_imports')
