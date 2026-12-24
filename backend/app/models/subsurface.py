"""M10: groundwater and infiltration observations."""

import uuid
from datetime import date

from sqlalchemy import Date, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.geo import geom_column, gist


class GroundwaterObservation(Base):
    """Depth to water below ground level (m) at a well on a date."""

    __tablename__ = "groundwater_observations"
    __table_args__ = (UniqueConstraint("dataset_version_id", "well_id", "obs_date"),
                      Index("ix_gw_project_well_date", "project_id", "well_id", "obs_date"),
                      gist("groundwater_observations"))

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    dataset_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE"), index=True)
    well_id: Mapped[str] = mapped_column(String(120))
    obs_date: Mapped[date] = mapped_column(Date)
    depth_mbgl: Mapped[float] = mapped_column(Float)
    geom = geom_column("POINT")


class InfiltrationObservation(Base):
    """Field infiltration test (e.g. double-ring) result in mm/h."""

    __tablename__ = "infiltration_observations"
    __table_args__ = (gist("infiltration_observations"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"),
                                                  index=True)
    dataset_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[str] = mapped_column(String(120))
    obs_date: Mapped[date | None] = mapped_column(Date)
    rate_mm_h: Mapped[float] = mapped_column(Float)
    method: Mapped[str | None] = mapped_column(String(80))
    geom = geom_column("POINT")
