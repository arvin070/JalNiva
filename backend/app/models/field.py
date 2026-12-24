"""M35 offline field verification: assignments, synced submissions, photos, decisions.

Submissions are created on devices (client UUIDs) and synchronised. Each submission keeps a
revision counter and, per revision, which sections changed, so concurrent edits of
different sections merge and edits of the same section are reported as conflicts.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow

SECTIONS = ("gps", "measurements", "soil", "stream", "land_remarks", "community_feedback",
            "hazards", "recommendation", "notes")


class FieldAssignment(UUIDPk, Base):
    """status: assigned | in_progress | submitted | closed | cancelled."""

    __tablename__ = "field_assignments"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    candidate_site_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="CASCADE"), index=True)
    assignee_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True)
    assigned_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    due_on: Mapped[date | None] = mapped_column(Date)
    instructions: Mapped[str | None] = mapped_column(Text)
    purpose: Mapped[str] = mapped_column(String(40), default="verification")
    status: Mapped[str] = mapped_column(String(20), default="assigned")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FieldSubmission(UUIDPk, Base):
    """id is the client-generated UUID. status: submitted | accepted | rejected |
    reassessment_requested (set from officer decisions)."""

    __tablename__ = "field_submissions"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    candidate_site_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="CASCADE"), index=True)
    assignment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("field_assignments.id", ondelete="SET NULL"))
    surveyor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    device_id: Mapped[str | None] = mapped_column(String(80))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    gps_accuracy_m: Mapped[float | None] = mapped_column(Float)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)  # section -> values
    revision: Mapped[int] = mapped_column(Integer, default=1)
    revisions: Mapped[list] = mapped_column(JSONB, default=list)  # [{rev, sections, by, at}]
    status: Mapped[str] = mapped_column(String(30), default="submitted")
    survey_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("surveys.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FieldPhoto(UUIDPk, Base):
    """id is the client-generated UUID; re-uploading the same photo is a no-op."""

    __tablename__ = "field_photos"

    submission_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("field_submissions.id", ondelete="CASCADE"), index=True)
    storage_uri: Mapped[str] = mapped_column(String(500))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    media_type: Mapped[str | None] = mapped_column(String(60))
    caption: Mapped[str | None] = mapped_column(String(300))
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # device position when the photo was taken, and any position in the file's EXIF
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    gps_accuracy_m: Mapped[float | None] = mapped_column(Float)
    exif: Mapped[dict] = mapped_column(JSONB, default=dict)
    uploaded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SiteDecision(UUIDPk, Base):
    """An officer's field decision on a candidate site. decision: accept | reject |
    request_reassessment."""

    __tablename__ = "site_decisions"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    candidate_site_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidate_sites.id", ondelete="CASCADE"), index=True)
    submission_ids: Mapped[list] = mapped_column(JSONB, default=list)
    decision: Mapped[str] = mapped_column(String(30))
    reasons: Mapped[str] = mapped_column(Text)
    officer_designation: Mapped[str] = mapped_column(String(200))
    decided_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    recalculation: Mapped[dict] = mapped_column(JSONB, default=dict)


class FieldSyncOp(Base):
    """Idempotency log: a repeated operation id returns the stored outcome."""

    __tablename__ = "field_sync_ops"

    op_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    outcome: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
