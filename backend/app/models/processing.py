"""M05+: asynchronous processing jobs with progress and reproducibility metadata."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.base import UUIDPk, utcnow


class ProcessingJob(UUIDPk, Base):
    """One processing run (preprocess, terrain, hydrology, drainage, groundwater...).

    `inputs` (dataset version ids + SHA-256), `params`, `params_hash` and `software`
    together make a run reproducible; `outputs` lists everything it produced.
    """

    __tablename__ = "processing_jobs"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    job_type: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    stage: Mapped[str | None] = mapped_column(String(120))
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    params_hash: Mapped[str | None] = mapped_column(String(64))
    inputs: Mapped[list] = mapped_column(JSONB, default=list)
    outputs: Mapped[dict] = mapped_column(JSONB, default=dict)
    software: Mapped[dict] = mapped_column(JSONB, default=dict)
    warnings: Mapped[list] = mapped_column(JSONB, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    log: Mapped[list] = mapped_column(JSONB, default=list)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2)
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def add_log(self, message: str) -> None:
        self.log = [*(self.log or []), {"at": utcnow().isoformat(), "message": message}][-200:]
