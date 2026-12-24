"""M14: verified real-world site outcomes (training labels) and trained ranking models."""

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow

# Only real-world evidence may become a training label. Labels derived from rules,
# scores or model outputs are refused at insert time.
LABEL_ORIGINS = ("field_inspection", "monitoring_record", "completion_report",
                 "independent_evaluation")


class SiteOutcome(UUIDPk, Base):
    __tablename__ = "site_outcomes"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    candidate_site_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="CASCADE"), index=True)
    structure_type: Mapped[str] = mapped_column(String(40))
    successful: Mapped[bool] = mapped_column(Boolean)
    performance_metric: Mapped[str | None] = mapped_column(String(80))
    performance_value: Mapped[float | None] = mapped_column(Float)
    observed_from: Mapped[date | None] = mapped_column(Date)
    observed_to: Mapped[date | None] = mapped_column(Date)
    label_origin: Mapped[str] = mapped_column(String(40))
    verification_source: Mapped[str] = mapped_column(Text)
    verified_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text)


class RankingModel(UUIDPk, Base):
    __tablename__ = "ranking_models"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    algorithm: Mapped[str] = mapped_column(String(30))
    features: Mapped[list] = mapped_column(JSONB)
    hyperparameters: Mapped[dict] = mapped_column(JSONB, default=dict)
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict)
    feature_importance: Mapped[dict] = mapped_column(JSONB, default=dict)
    training: Mapped[dict] = mapped_column(JSONB, default=dict)
    labels_used: Mapped[int] = mapped_column(Integer)
    model_uri: Mapped[str] = mapped_column(String(500))
    checksum_sha256: Mapped[str] = mapped_column(String(64))
    trained_on_demo_data: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
