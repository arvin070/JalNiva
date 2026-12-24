"""In-process asynchronous job runner.

- Jobs are rows in `processing_jobs`; the row is the source of truth for status,
  progress, logs and outputs, so a later Celery runner can replace the thread pool.
- Handlers write into a private work directory and register outputs only at the end in
  one transaction: a failed or cancelled job leaves no partial results.
- Transient failures (database/network) are retried up to `max_attempts`.
- On startup, jobs left "running" by a crash are marked failed (retryable) and queued
  jobs are resubmitted.
"""

import hashlib
import json
import shutil
import tempfile
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.ingest.http import SourceUnavailableError
from app.ingest.storage import ObjectStore
from app.models.processing import ProcessingJob

log = get_logger(__name__)


class JobCancelled(Exception):
    pass


TRANSIENT = (OperationalError, SourceUnavailableError, TimeoutError)


def _now() -> datetime:
    return datetime.now(UTC)


def software_versions() -> dict[str, str]:
    import geopandas
    import numpy
    import pyproj
    import rasterio
    import scipy
    import shapely

    out = {"numpy": numpy.__version__, "rasterio": rasterio.__version__,
           "gdal": rasterio.__gdal_version__, "pyproj": pyproj.__version__,
           "proj": pyproj.proj_version_str, "shapely": shapely.__version__,
           "geos": shapely.geos_version_string, "geopandas": geopandas.__version__,
           "scipy": scipy.__version__}
    try:
        import pysheds
        out["pysheds"] = getattr(pysheds, "__version__", "0.5")
    except ImportError:
        pass
    return out


def params_hash(job_type: str, params: dict, inputs: list[dict]) -> str:
    payload = {"job_type": job_type, "params": params,
               "inputs": sorted((i.get("checksum_sha256") or str(i.get("id"))) for i in inputs)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class JobContext:
    job_id: uuid.UUID
    project_id: uuid.UUID
    user_id: uuid.UUID | None
    params: dict[str, Any]
    settings: Settings
    factory: sessionmaker
    store: ObjectStore
    work_dir: Path
    warnings: list[str] = field(default_factory=list)

    def progress(self, fraction: float, stage: str, message: str | None = None) -> None:
        """Record progress in a separate short transaction and honour cancellation."""
        with self.factory() as db:
            job = db.get(ProcessingJob, self.job_id)
            job.progress = round(max(0.0, min(1.0, fraction)), 4)
            job.stage = stage[:120]
            job.heartbeat_at = _now()
            if message:
                job.add_log(message)
            cancel = job.cancel_requested
            db.commit()
        if cancel:
            raise JobCancelled()

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def session(self) -> Session:
        return self.factory()


Handler = Callable[[JobContext], dict[str, Any]]
HANDLERS: dict[str, Handler] = {}


def handler(job_type: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        HANDLERS[job_type] = fn
        return fn
    return deco


_executor: ThreadPoolExecutor | None = None
_lock = threading.Lock()


def _pool(settings: Settings) -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=max(1, settings.processing_workers),
                                           thread_name_prefix="jalniva-job")
        return _executor


def shutdown() -> None:
    global _executor
    with _lock:
        if _executor is not None:
            _executor.shutdown(wait=False, cancel_futures=True)
            _executor = None


def submit(job_id: uuid.UUID, settings: Settings, factory: sessionmaker) -> None:
    if settings.processing_mode == "inline":
        run_job(job_id, settings, factory)
    else:
        _pool(settings).submit(run_job, job_id, settings, factory)


def run_job(job_id: uuid.UUID, settings: Settings, factory: sessionmaker) -> None:
    with factory() as db:
        # Atomic claim: only one worker can move a job from queued to running.
        claimed = db.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id, ProcessingJob.status == "queued")
            .values(status="running", started_at=_now(), heartbeat_at=_now(),
                    attempts=ProcessingJob.attempts + 1)
        ).rowcount
        db.commit()
        if not claimed:
            return
        job = db.get(ProcessingJob, job_id)
        fn = HANDLERS.get(job.job_type)
        store = ObjectStore(settings.storage_dir)
        work = Path(tempfile.mkdtemp(prefix=f"{job.job_type}-", dir=store.root / "work"))
        ctx = JobContext(job.id, job.project_id, job.created_by_id, dict(job.params), settings,
                         factory, store, work)
        attempts, max_attempts = job.attempts, job.max_attempts

    outcome: dict[str, Any] = {}
    status, error, retry = "succeeded", None, False
    try:
        if fn is None:
            raise AppError(f"No handler for job type '{job.job_type}'")
        ctx.progress(0.0, "starting", f"attempt {attempts}")
        outcome = fn(ctx) or {}
    except JobCancelled:
        status = "cancelled"
    except TRANSIENT as exc:
        retry = attempts < max_attempts
        status = "queued" if retry else "failed"
        error = f"{type(exc).__name__}: {str(exc)[:500]}"
    except AppError as exc:
        status, error = "failed", exc.message
        if exc.details:
            error = f"{exc.message} ({json.dumps(exc.details, default=str)[:500]})"
    except Exception as exc:  # unexpected: log the traceback, keep the message short
        log.exception("job_failed", extra={"job_id": str(job_id)})
        status, error = "failed", f"{type(exc).__name__}: {str(exc)[:500]}"
    finally:
        shutil.rmtree(work, ignore_errors=True)

    with factory() as db:
        job = db.get(ProcessingJob, job_id)
        job.status = status
        job.error = error
        job.warnings = list(dict.fromkeys([*(job.warnings or []), *ctx.warnings]))
        if status == "succeeded":
            job.progress, job.stage = 1.0, "done"
            job.outputs = outcome
        job.add_log({"succeeded": "finished", "cancelled": "cancelled",
                     "queued": f"transient error, retrying: {error}",
                     "failed": f"failed: {error}"}[status])
        job.finished_at = None if retry else _now()
        db.commit()
    if retry:
        submit(job_id, settings, factory)


def recover_jobs(settings: Settings, factory: sessionmaker) -> int:
    """Run at startup: fail interrupted jobs (they can be retried) and resubmit queued ones."""
    with factory() as db:
        interrupted = db.execute(
            update(ProcessingJob).where(ProcessingJob.status == "running")
            .values(status="failed", error="Interrupted by a server restart; retry the job",
                    finished_at=_now())
        ).rowcount
        queued = db.scalars(select(ProcessingJob.id).where(ProcessingJob.status == "queued")).all()
        db.commit()
    for job_id in queued:
        submit(job_id, settings, factory)
    return interrupted + len(queued)


def create_job(db: Session, *, project_id: uuid.UUID, job_type: str, params: dict,
               inputs: list[dict], user_id: uuid.UUID | None) -> ProcessingJob:
    job = ProcessingJob(project_id=project_id, job_type=job_type, params=params,
                        inputs=inputs, params_hash=params_hash(job_type, params, inputs),
                        software=software_versions(), created_by_id=user_id)
    job.add_log("queued")
    db.add(job)
    db.flush()
    return job


def work_subdir(ctx: JobContext, name: str) -> Path:
    path = ctx.work_dir / name
    path.mkdir(parents=True, exist_ok=True)
    return path

