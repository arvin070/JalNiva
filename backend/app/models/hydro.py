"""M09: rainfall observations and stored analysis results."""

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow
from app.models.geo import geom_column, gist


class RainfallObservation(Base):
    """Daily rainfall (mm) at a station, imported from a dataset version."""

    __tablename__ = "rainfall_observations"
    __table_args__ = (UniqueConstraint("dataset_version_id", "station_id", "obs_date"),
                      Index("ix_rainfall_project_station_date", "project_id", "station_id",
                            "obs_date"), gist("rainfall_observations"))

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    dataset_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE"), index=True)
    station_id: Mapped[str] = mapped_column(String(120))
    obs_date: Mapped[date] = mapped_column(Date)
    rainfall_mm: Mapped[float] = mapped_column(Float)
    geom = geom_column("POINT", nullable=True)


class AnalysisResult(UUIDPk, Base):
    """A stored, reproducible calculation (runoff estimate, groundwater layer summary...)."""

    __tablename__ = "analysis_results"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    params_hash: Mapped[str] = mapped_column(String(64))
    inputs: Mapped[list] = mapped_column(JSONB, default=list)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    software: Mapped[dict] = mapped_column(JSONB, default=dict)
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("processing_jobs.id", ondelete="SET NULL"))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
