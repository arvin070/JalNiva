"""M18: documents registered against permission requirements, and officer verifications."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow

VERIFICATION_STATUSES = ("verified_obtained", "verified_not_required", "rejected",
                         "information_requested")


class ComplianceDocument(UUIDPk, Base):
    __tablename__ = "compliance_documents"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    candidate_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="CASCADE"), index=True)
    registry_version: Mapped[str] = mapped_column(String(40))
    rule_id: Mapped[str] = mapped_column(String(80))
    document_id: Mapped[str] = mapped_column(String(80))
    title: Mapped[str] = mapped_column(String(300))
    reference: Mapped[str] = mapped_column(String(300))  # file number / dataset version / URL
    notes: Mapped[str | None] = mapped_column(Text)
    submitted_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ComplianceVerification(UUIDPk, Base):
    """Recorded only by an authorised officer; the system never sets these itself."""

    __tablename__ = "compliance_verifications"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    candidate_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="CASCADE"), index=True)
    registry_version: Mapped[str] = mapped_column(String(40))
    rule_id: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(30))
    officer_designation: Mapped[str] = mapped_column(String(200))
    evidence_reference: Mapped[str] = mapped_column(String(300))
    notes: Mapped[str | None] = mapped_column(Text)
    verified_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
