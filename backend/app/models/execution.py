"""M28: preliminary execution plans and the records that gate construction.

Approval, budget-release and inspection records are entered by authorised officers with
their references; the system never creates them. Construction tasks are 'ready to start'
only when the required records exist.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow

RECORD_TYPES = ("technical_sanction", "administrative_approval", "budget_release",
                "work_order", "inspection", "progress")


class ExecutionPlan(UUIDPk, Base):
    __tablename__ = "execution_plans"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    design_record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("design_records.id", ondelete="CASCADE"), index=True)
    boq_document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("boq_documents.id", ondelete="CASCADE"), index=True)
    boq_revision: Mapped[int] = mapped_column(Integer)
    cost_estimate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("cost_estimates.id", ondelete="SET NULL"))
    template_version: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    start_date: Mapped[date] = mapped_column(Date)
    parameters: Mapped[dict] = mapped_column(JSONB, default=dict)
    budget_stages: Mapped[list] = mapped_column(JSONB, default=list)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    history: Mapped[list] = mapped_column(JSONB, default=list)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExecutionRecord(UUIDPk, Base):
    """record_type: technical_sanction | administrative_approval | budget_release |
    work_order | inspection (task_id, outcome) | progress (task_id, outcome started /
    completed). status: valid | revoked."""

    __tablename__ = "execution_records"

    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("execution_plans.id", ondelete="CASCADE"), index=True)
    record_type: Mapped[str] = mapped_column(String(40), index=True)
    task_id: Mapped[str | None] = mapped_column(String(20))
    stage: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[str | None] = mapped_column(String(30))
    amount: Mapped[float | None] = mapped_column()
    reference: Mapped[str] = mapped_column(String(300))
    officer_designation: Mapped[str | None] = mapped_column(String(200))
    record_date: Mapped[date] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="valid")
    recorded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_reason: Mapped[str | None] = mapped_column(Text)
