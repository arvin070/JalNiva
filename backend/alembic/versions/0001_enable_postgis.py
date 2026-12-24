"""M01: enable the PostGIS and PostGIS raster extensions.

Revision ID: 0001_enable_postgis
Revises:
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001_enable_postgis"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    # Raster support is split out of core PostGIS since 3.0; later GIS modules need it.
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis_raster")


def downgrade() -> None:
    # Extensions are left in place: other database objects (spatial_ref_sys, other
    # schemas) may depend on them, and dropping PostGIS is never a safe automatic step.
    pass
