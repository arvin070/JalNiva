"""M03: geospatial data model.

Conventions
- Geometry is stored in EPSG:4326 (typmod-enforced). Metric values (area_m2, length_m)
  are computed in the project's projected CRS (default UTM 43N, EPSG:32643) and stored.
- Every feature records where it came from: `dataset_version_id` (imported data) and/or
  `origin` (import | manual | model | survey), plus `confidence` (0–1) and `is_demo`.
- Ownership is never inferred: land parcels default to ownership "unknown", unverified.
"""

import uuid
from datetime import date, datetime

from geoalchemy2 import Geometry
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base
from app.models.base import Timestamps, UUIDPk, utcnow


def geom_column(kind: str, nullable: bool = False):
    # spatial_index=False: GiST indexes are declared explicitly (migration + __table_args__).
    return mapped_column(Geometry(kind, srid=4326, spatial_index=False), nullable=nullable)


def gist(table: str, column: str = "geom") -> Index:
    return Index(f"ix_{table}_{column}_gist", column, postgresql_using="gist")


def valid_geom(table: str, column: str = "geom") -> CheckConstraint:
    return CheckConstraint(f"{column} IS NULL OR ST_IsValid({column})",
                           name=f"ck_{table}_{column}_valid")


class Provenance:
    """Columns shared by every feature table."""

    dataset_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="SET NULL")
    )
    origin: Mapped[str] = mapped_column(String(20), default="manual")
    confidence: Mapped[float | None] = mapped_column(Float)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    notes: Mapped[str | None] = mapped_column(Text)


# ---- datasets: catalogue, versions, provenance and quality -------------------------------


class Dataset(UUIDPk, Timestamps, Base):
    """A logical dataset (e.g. "SRTM DEM, Kanniyakumari"). Content lives in versions."""

    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint("project_id", "slug"),
        # NULLs are distinct in UNIQUE constraints, so shared slugs need their own index.
        Index("uq_datasets_shared_slug", "slug", unique=True,
              postgresql_where=text("project_id IS NULL")),
    )

    # NULL project = shared reference data readable by every authenticated user.
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    slug: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(40), index=True)
    description: Mapped[str | None] = mapped_column(Text)
    source_name: Mapped[str] = mapped_column(String(200))
    source_url: Mapped[str | None] = mapped_column(String(1000))
    license: Mapped[str | None] = mapped_column(String(200))
    attribution: Mapped[str | None] = mapped_column(String(500))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # M05: raw (as acquired) | processed (preprocessed copy) | derived (analysis output)
    processing_level: Mapped[str] = mapped_column(String(20), default="raw",
                                                  server_default="raw")
    # Restricted datasets (e.g. cadastral records) are visible to project members only.
    is_restricted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    versions: Mapped[list["DatasetVersion"]] = relationship(
        back_populates="dataset", order_by="DatasetVersion.version",
        cascade="all, delete-orphan",
    )


class DatasetVersion(UUIDPk, Base):
    """An immutable snapshot of a dataset with its provenance and quality metadata."""

    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "version"),
        gist("dataset_versions", "footprint"),
        valid_geom("dataset_versions", "footprint"),
        CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
                        name="ck_dataset_versions_confidence"),
    )

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("datasets.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="ready")
    # Storage
    storage_uri: Mapped[str | None] = mapped_column(String(1000))
    file_format: Mapped[str | None] = mapped_column(String(30))
    file_name: Mapped[str | None] = mapped_column(String(300))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    # Spatial reference and extent
    source_crs: Mapped[str | None] = mapped_column(String(300))
    footprint = geom_column("POLYGON", nullable=True)
    resolution_m: Mapped[float | None] = mapped_column(Float)
    feature_count: Mapped[int | None] = mapped_column(Integer)
    # Units of the measured quantity (e.g. "m" for DEM, "mm/day" for rainfall)
    units: Mapped[str | None] = mapped_column(String(60))
    # Time
    acquired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Quality
    confidence: Mapped[float | None] = mapped_column(Float)
    positional_accuracy_m: Mapped[float | None] = mapped_column(Float)
    completeness_pct: Mapped[float | None] = mapped_column(Float)
    quality_flags: Mapped[list] = mapped_column(JSONB, default=list)
    quality_notes: Mapped[str | None] = mapped_column(Text)
    # Lineage: inputs, tools and parameters that produced this version
    lineage: Mapped[dict] = mapped_column(JSONB, default=dict)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    dataset: Mapped[Dataset] = relationship(back_populates="versions")


# ---- reference geography ---------------------------------------------------------------


class AdministrativeBoundary(UUIDPk, Timestamps, Provenance, Base):
    """Shared reference layer (state/district/taluk/block/village...). Not project-scoped."""

    __tablename__ = "administrative_boundaries"
    __table_args__ = (gist("administrative_boundaries"), valid_geom("administrative_boundaries"),
                      Index("ix_admin_level_name", "level", "name"))

    name: Mapped[str] = mapped_column(String(200))
    level: Mapped[str] = mapped_column(String(30))
    # Local Government Directory / Census code where the source provides one.
    code: Mapped[str | None] = mapped_column(String(40), index=True)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("administrative_boundaries.id", ondelete="SET NULL")
    )
    area_m2: Mapped[float | None] = mapped_column(Float)
    geom = geom_column("MULTIPOLYGON")


class HazardZone(UUIDPk, Timestamps, Provenance, Base):
    __tablename__ = "hazard_zones"
    __table_args__ = (gist("hazard_zones"), valid_geom("hazard_zones"))

    # NULL project = shared reference hazard layer.
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    hazard_type: Mapped[str] = mapped_column(String(40))
    severity: Mapped[str | None] = mapped_column(String(20))
    return_period_years: Mapped[float | None] = mapped_column(Float)
    area_m2: Mapped[float | None] = mapped_column(Float)
    geom = geom_column("MULTIPOLYGON")


# ---- project-scoped analysis layers ----------------------------------------------------


class TerrainProduct(UUIDPk, Timestamps, Provenance, Base):
    """A raster terrain product (DEM, slope, flow accumulation...). Pixels stay in a COG
    file; the database keeps its footprint, statistics and provenance."""

    __tablename__ = "terrain_products"
    __table_args__ = (gist("terrain_products", "footprint"),
                      valid_geom("terrain_products", "footprint"))

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    product_type: Mapped[str] = mapped_column(String(40))
    # Storage path of the product file: GeoTIFF for rasters, GeoJSON for contours.
    raster_uri: Mapped[str] = mapped_column(String(1000))
    # M06: the job that produced it, file format, parameters and measurement limitations.
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"), index=True)
    file_format: Mapped[str] = mapped_column(String(20), default="geotiff",
                                             server_default="geotiff")
    checksum_sha256: Mapped[str | None] = mapped_column(String(64))
    parameters: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    limitations: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    crs_epsg: Mapped[int | None] = mapped_column(Integer)
    resolution_m: Mapped[float | None] = mapped_column(Float)
    units: Mapped[str | None] = mapped_column(String(40))
    stats: Mapped[dict] = mapped_column(JSONB, default=dict)
    footprint = geom_column("POLYGON")


class Watershed(UUIDPk, Timestamps, Provenance, Base):
    __tablename__ = "watersheds"
    __table_args__ = (gist("watersheds"), valid_geom("watersheds"),
                      gist("watersheds", "outlet"), gist("watersheds", "incremental_geom"),
                      valid_geom("watersheds", "incremental_geom"))

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    code: Mapped[str | None] = mapped_column(String(40))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("watersheds.id", ondelete="SET NULL")
    )
    level: Mapped[str | None] = mapped_column(String(30))
    area_m2: Mapped[float | None] = mapped_column(Float)
    geom = geom_column("MULTIPOLYGON")
    outlet = geom_column("POINT", nullable=True)
    # M07 delineation results. `geom`/`area_m2` = the whole catchment draining to the
    # outlet; `incremental_*` = only the part not covered by upstream sub-watersheds.
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"), index=True)
    incremental_geom = geom_column("MULTIPOLYGON", nullable=True)
    incremental_area_m2: Mapped[float | None] = mapped_column(Float)
    cell_count: Mapped[int | None] = mapped_column(Integer)
    is_complete: Mapped[bool | None] = mapped_column(Boolean)
    flags: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    elevation_stats: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    drainage_meta: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class WatershedLink(Base):
    """Flow topology between delineated watersheds: upstream drains into downstream."""

    __tablename__ = "watershed_links"

    upstream_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("watersheds.id", ondelete="CASCADE"), primary_key=True)
    downstream_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("watersheds.id", ondelete="CASCADE"), primary_key=True, index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="CASCADE"))


class DrainageLine(UUIDPk, Timestamps, Provenance, Base):
    __tablename__ = "drainage_lines"
    __table_args__ = (gist("drainage_lines"), valid_geom("drainage_lines"))

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    watershed_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("watersheds.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str | None] = mapped_column(String(200))
    stream_order: Mapped[int | None] = mapped_column(Integer)
    flow_type: Mapped[str | None] = mapped_column(String(20))  # perennial / ephemeral
    length_m: Mapped[float | None] = mapped_column(Float)
    geom = geom_column("LINESTRING")
    # M08 network topology for DEM-derived segments (origin = "model").
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"), index=True)
    segment_key: Mapped[int | None] = mapped_column(Integer)
    from_node_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drainage_nodes.id", ondelete="SET NULL"))
    to_node_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drainage_nodes.id", ondelete="SET NULL"))
    downstream_line_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drainage_lines.id", ondelete="SET NULL"), index=True)
    shreve_magnitude: Mapped[int | None] = mapped_column(Integer)
    upstream_area_km2: Mapped[float | None] = mapped_column(Float)
    channel_slope_pct: Mapped[float | None] = mapped_column(Float)
    reference_match_fraction: Mapped[float | None] = mapped_column(Float)


class DrainageNode(UUIDPk, Base):
    """Network node: source, confluence or outlet of DEM-derived streams."""

    __tablename__ = "drainage_nodes"
    __table_args__ = (gist("drainage_nodes"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="CASCADE"), index=True)
    node_type: Mapped[str] = mapped_column(String(20))
    stream_order: Mapped[int | None] = mapped_column(Integer)
    upstream_area_km2: Mapped[float | None] = mapped_column(Float)
    elevation_m: Mapped[float | None] = mapped_column(Float)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    geom = geom_column("POINT")


class LandParcel(UUIDPk, Timestamps, Provenance, Base):
    __tablename__ = "land_parcels"
    __table_args__ = (gist("land_parcels"), valid_geom("land_parcels"),
                      Index("ix_land_parcels_survey", "project_id", "village", "survey_number"))

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    survey_number: Mapped[str | None] = mapped_column(String(60))
    village: Mapped[str | None] = mapped_column(String(120))
    land_use: Mapped[str | None] = mapped_column(String(60))
    ownership_type: Mapped[str] = mapped_column(String(30), default="unknown")
    # True only when confirmed against an authorised record named in verification_source.
    ownership_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verification_source: Mapped[str | None] = mapped_column(String(300))
    area_m2: Mapped[float | None] = mapped_column(Float)
    geom = geom_column("MULTIPOLYGON")
    # M17 cadastral attributes, exactly as in the source record.
    subdivision: Mapped[str | None] = mapped_column(String(60))
    taluk: Mapped[str | None] = mapped_column(String(120))
    district: Mapped[str | None] = mapped_column(String(120))
    land_classification: Mapped[str | None] = mapped_column(String(200))
    ownership_category_source: Mapped[str | None] = mapped_column(String(200))
    record_reference: Mapped[str | None] = mapped_column(String(200))
    is_disputed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Personal information (owner names etc.): returned only with land:pii_read.
    owner_details: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class CandidateSite(UUIDPk, Timestamps, Provenance, Base):
    __tablename__ = "candidate_sites"
    __table_args__ = (
        gist("candidate_sites"),
        CheckConstraint("suitability_score IS NULL OR "
                        "(suitability_score >= 0 AND suitability_score <= 100)",
                        name="ck_candidate_sites_score"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    watershed_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("watersheds.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str | None] = mapped_column(String(200))
    structure_type: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="proposed")
    suitability_score: Mapped[float | None] = mapped_column(Float)
    rationale: Mapped[dict] = mapped_column(JSONB, default=dict)
    elevation_m: Mapped[float | None] = mapped_column(Float)
    geom = geom_column("POINT")
    # M11 automated generation. `rationale` holds the supporting evidence.
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"), index=True)
    candidate_code: Mapped[str | None] = mapped_column(String(40))
    method: Mapped[str | None] = mapped_column(String(20))  # stream | area | manual
    cluster_code: Mapped[str | None] = mapped_column(String(20))
    indicators: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    flags: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    drainage_line_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drainage_lines.id", ondelete="SET NULL"))


class Structure(UUIDPk, Timestamps, Provenance, Base):
    """An existing or planned water conservation structure."""

    __tablename__ = "structures"
    __table_args__ = (gist("structures"), gist("structures", "footprint"),
                      gist("structures", "alignment"), valid_geom("structures", "footprint"),
                      valid_geom("structures", "alignment"))

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    candidate_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="SET NULL")
    )
    name: Mapped[str | None] = mapped_column(String(200))
    structure_type: Mapped[str] = mapped_column(String(40))
    lifecycle: Mapped[str] = mapped_column(String(20), default="planned")
    capacity_m3: Mapped[float | None] = mapped_column(Float)
    design: Mapped[dict] = mapped_column(JSONB, default=dict)
    geom = geom_column("POINT")
    footprint = geom_column("POLYGON", nullable=True)
    alignment = geom_column("LINESTRING", nullable=True)


class Survey(UUIDPk, Timestamps, Provenance, Base):
    __tablename__ = "surveys"
    __table_args__ = (gist("surveys"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    candidate_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="SET NULL")
    )
    structure_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("structures.id", ondelete="SET NULL")
    )
    surveyed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    gps_accuracy_m: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="submitted")
    observations: Mapped[dict] = mapped_column(JSONB, default=dict)
    verified_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    geom = geom_column("POINT")


class ProjectVersion(UUIDPk, Base):
    """A frozen snapshot of a project's decision layers, for review and comparison."""

    __tablename__ = "project_versions"
    __table_args__ = (UniqueConstraint("project_id", "version"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    checksum_sha256: Mapped[str] = mapped_column(String(64))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EnvironmentalFeature(UUIDPk, Timestamps, Provenance, Base):
    """M16: forest, protected area, wetland, water body, habitat, agriculture and other
    ecological restriction polygons from authorised datasets (shared when project is NULL)."""

    __tablename__ = "environmental_features"
    __table_args__ = (gist("environmental_features"), valid_geom("environmental_features"),
                      Index("ix_env_features_category", "category"))

    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    category: Mapped[str] = mapped_column(String(40))
    name: Mapped[str | None] = mapped_column(String(300))
    legal_status: Mapped[str | None] = mapped_column(String(200))
    source_reference: Mapped[str | None] = mapped_column(String(500))
    area_m2: Mapped[float | None] = mapped_column(Float)
    geom = geom_column("MULTIPOLYGON")
