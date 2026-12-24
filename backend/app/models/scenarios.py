"""M22: imported specialist hydraulic simulation results."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow


class HydraulicImport(UUIDPk, Base):
    """A result produced outside JALNIVA (e.g. HEC-RAS, HEC-HMS, MIKE). JALNIVA stores and
    displays it with its provenance; it never validates it. status: imported → reviewed |
    rejected by an engineer (review records only that the import was checked for
    completeness and applicability, not that the model is correct)."""

    __tablename__ = "hydraulic_imports"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    candidate_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="SET NULL"), index=True)
    software: Mapped[str] = mapped_column(String(120))
    software_version: Mapped[str | None] = mapped_column(String(60))
    modeller: Mapped[str] = mapped_column(String(200))
    scenario_name: Mapped[str] = mapped_column(String(200))
    result_type: Mapped[str] = mapped_column(String(40))
    validation_statement: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="imported")
    imported_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_notes: Mapped[str | None] = mapped_column(Text)
