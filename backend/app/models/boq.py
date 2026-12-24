"""M25: preliminary bills of quantities tied to a reviewed design revision."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow


class BoqDocument(UUIDPk, Base):
    """status: draft → submitted → reviewed | changes_requested (→ draft)."""

    __tablename__ = "boq_documents"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    design_record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("design_records.id", ondelete="CASCADE"), index=True)
    design_revision: Mapped[int] = mapped_column(Integer)
    template_version: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    parameters: Mapped[dict] = mapped_column(JSONB, default=dict)
    rates: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(30), default="draft", index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    history: Mapped[list] = mapped_column(JSONB, default=list)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_notes: Mapped[str | None] = mapped_column(Text)


class BoqItem(UUIDPk, Base):
    __tablename__ = "boq_items"
    __table_args__ = (UniqueConstraint("document_id", "code"),)

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("boq_documents.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(String(400))
    unit: Mapped[str] = mapped_column(String(30))
    formula: Mapped[str | None] = mapped_column(Text)
    computed_quantity: Mapped[float | None] = mapped_column(Float)
    quantity: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(30))
    source: Mapped[str] = mapped_column(String(20), default="template")
    inputs_used: Mapped[dict] = mapped_column(JSONB, default=dict)
    missing: Mapped[list] = mapped_column(JSONB, default=list)
    flags: Mapped[list] = mapped_column(JSONB, default=list)
    assumptions: Mapped[list] = mapped_column(JSONB, default=list)
    override: Mapped[dict | None] = mapped_column(JSONB)
    notes: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, default=0)
