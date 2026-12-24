"""M31 permission and approval workflow.

A PermitCase follows one permission requirement (an M18 registry rule) for one candidate
site, or project-wide, through internal preparation and review, the recorded submission,
department verification, objections, resubmission and the recorded decision.

`stage` is OUR internal workflow position. It is never an official government decision.
A decision counts as official only when it was recorded with an attached order document
and then verified by a different officer (decision_verified); verification also writes an
M18 ComplianceVerification so the rest of the platform sees it.

PermitEvent and PermitEvidence rows are append-only (database triggers refuse UPDATE and
DELETE) and each case's events form a SHA-256 hash chain.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow


class PermitCase(UUIDPk, Base):
    __tablename__ = "permit_cases"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    candidate_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="CASCADE"), index=True)
    registry_version: Mapped[str] = mapped_column(String(40))
    rule_id: Mapped[str] = mapped_column(String(80))
    title: Mapped[str] = mapped_column(String(300))
    department: Mapped[str] = mapped_column(String(40), index=True)
    # From the registry (often marked "(verify)"); the user may correct it per case.
    authority_designation: Mapped[str] = mapped_column(String(200))
    authority_office: Mapped[str | None] = mapped_column(String(300))
    applicability: Mapped[str] = mapped_column(String(20))  # applicable | undetermined
    stage: Mapped[str] = mapped_column(String(30), index=True, default="preparing")
    stage_since: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    cycle: Mapped[int] = mapped_column(Integer, default=0)  # submissions made so far
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True)
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    # Deadlines are user-entered planning dates with a stated source, never invented
    # statutory periods.
    target_submission_on: Mapped[date | None] = mapped_column(Date)
    response_due_on: Mapped[date | None] = mapped_column(Date)
    objection_response_due_on: Mapped[date | None] = mapped_column(Date)
    deadline_sources: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Registry prerequisites that apply to this scope (rule ids), plus manual ones (case ids)
    rule_dependencies: Mapped[list] = mapped_column(JSONB, default=list)
    extra_dependencies: Mapped[list] = mapped_column(JSONB, default=list)
    submission: Mapped[dict | None] = mapped_column(JSONB)  # latest recorded submission
    objection: Mapped[dict | None] = mapped_column(JSONB)  # open objection
    decision: Mapped[dict | None] = mapped_column(JSONB)  # recorded decision
    compliance_verification_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("compliance_verifications.id", ondelete="SET NULL"))
    last_event_seq: Mapped[int] = mapped_column(Integer, default=0)
    last_event_hash: Mapped[str] = mapped_column(String(64), default="0" * 64)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PermitEvent(Base):
    """Immutable status history. hash = sha256(prev_hash + canonical event JSON)."""

    __tablename__ = "permit_events"
    __table_args__ = (UniqueConstraint("case_id", "seq"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("permit_cases.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(40))
    from_stage: Mapped[str | None] = mapped_column(String(30))
    to_stage: Mapped[str] = mapped_column(String(30))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    actor_role: Mapped[str | None] = mapped_column(String(40))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class PermitEvidence(UUIDPk, Base):
    """A pinned document version (M29) supporting a case: a required document, an
    acknowledgement, an objection letter, a response or a decision order. The checksum is
    copied at link time so later tampering with the stored file is detectable."""

    __tablename__ = "permit_evidence"

    case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("permit_cases.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(30))
    requirement_id: Mapped[str | None] = mapped_column(String(80))
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("project_documents.id", ondelete="RESTRICT"))
    version: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)
    event_seq: Mapped[int | None] = mapped_column(Integer)
    linked_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PermitReminder(UUIDPk, Base):
    """A manual follow-up reminder. Deadline reminders are computed, not stored."""

    __tablename__ = "permit_reminders"

    case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("permit_cases.id", ondelete="CASCADE"), index=True)
    remind_on: Mapped[date] = mapped_column(Date, index=True)
    note: Mapped[str] = mapped_column(String(500))
    recipient_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dismissed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
