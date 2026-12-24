"""M32 preliminary Detailed Project Reports.

A DprReport is one report (a site, a village or a district plan). Every compile makes an
immutable DprVersion holding the full compiled content and its SHA-256, so an exported file
can always be traced to the records it was built from. Review status lives on the version:
only an `approved` version may be exported without the PRELIMINARY DRAFT banner, and even an
approved DPR is a preliminary planning document, never a technical sanction.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow


class DprReport(UUIDPk, Base):
    __tablename__ = "dpr_reports"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    scope: Mapped[str] = mapped_column(String(20))  # site | village | district
    candidate_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="SET NULL"))
    village: Mapped[str | None] = mapped_column(String(200))
    title: Mapped[str | None] = mapped_column(String(300))  # None: generated from scope
    inputs: Mapped[dict] = mapped_column(JSONB, default=dict)  # objectives etc., with source
    current_version: Mapped[int] = mapped_column(Integer, default=0)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DprVersion(UUIDPk, Base):
    """status: draft | in_review | returned | approved | superseded."""

    __tablename__ = "dpr_versions"
    __table_args__ = (UniqueConstraint("report_id", "version"),)

    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dpr_reports.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict] = mapped_column(JSONB)
    content_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    compiled_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    compiled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    submitted_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewer_designation: Mapped[str | None] = mapped_column(String(200))
    review_notes: Mapped[str | None] = mapped_column(Text)
    history: Mapped[list] = mapped_column(JSONB, default=list)
