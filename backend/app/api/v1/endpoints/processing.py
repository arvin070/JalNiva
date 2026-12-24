"""M05 processing APIs: preprocessing jobs, job status/progress, quality and missing data.

Jobs of every later module (terrain, hydrology, drainage, groundwater) use the same
job endpoints.
"""

import tempfile
import uuid
from pathlib import Path
from typing import Annotated, Any, Literal

import geopandas as gpd
from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import DB, Auth, Config, ProjectContext, load_project, require_project
from app.core.config import Settings
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission, has_permission
from app.ingest.formats import DataKind
from app.ingest.storage import ObjectStore
from app.models.processing import ProcessingJob
from app.processing import jobs, raster_ops, vector_ops
from app.processing.quality import score_version
from app.services import audit
from app.services.aoi import resolve_aoi
from app.services.datasets import get_readable, version_out
from app.services.processing_io import gdal_path, input_version, version_ref

router = APIRouter(prefix="/projects/{project_id}", tags=["processing"])

Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Importer = Annotated[ProjectContext, Depends(require_project(Permission.DATASET_IMPORT))]


def job_out(job: ProcessingJob) -> dict[str, Any]:
    return {c.key: getattr(job, c.key) for c in job.__table__.columns}


def start_job(db: Session, settings: Settings, ctx: ProjectContext, request: Request, *,
              job_type: str, params: dict, inputs: list[dict]) -> ProcessingJob:
    """Create, audit and submit a job. Shared by every processing module."""
    job = jobs.create_job(db, project_id=ctx.project.id, job_type=job_type, params=params,
                          inputs=inputs, user_id=ctx.auth.user.id)
    audit.record(db, f"processing.{job_type}", actor=ctx.auth.user, request=request,
                 entity_type="processing_job", entity_id=job.id,
                 organization_id=ctx.project.organization_id, project_id=ctx.project.id,
                 details={"params_hash": job.params_hash,
                          "inputs": [i.get("dataset_version_id") for i in inputs]})
    db.commit()
    factory = sessionmaker(bind=db.get_bind(), autoflush=False, expire_on_commit=False)
    jobs.submit(job.id, settings, factory)
    db.expire_all()
    return db.get(ProcessingJob, job.id)


class AOI(BaseModel):
    type: Literal["project", "bbox", "geometry", "boundary", "watershed", "study_area", "none"]
    bbox: list[float] | None = None
    geometry: dict | None = None
    boundary_id: uuid.UUID | None = None
    watershed_id: uuid.UUID | None = None
    key: str | None = None


class PreprocessIn(BaseModel):
    dataset_version_id: uuid.UUID
    target_crs: str = Field(default="project", description="'project' (metric CRS) or EPSG")
    aoi: AOI | None = None
    resolution_m: float | None = Field(default=None, gt=0, le=10000)
    resampling: Literal["nearest", "bilinear", "cubic", "average", "mode", "min",
                        "max"] | None = None
    align_to_version_id: uuid.UUID | None = None
    categorical: bool | None = None
    src_nodata: float | None = None
    fill_nodata_max_px: int | None = Field(default=None, ge=1, le=100)
    from_unit: str | None = None
    to_unit: str | None = None
    scale: float | None = Field(default=None, gt=0)
    repair: bool = True
    dedupe: bool = True
    explode: bool = False
    csv_mapping: dict[str, str] | None = None
    station_column: str | None = None


@router.post("/preprocess", status_code=status.HTTP_202_ACCEPTED)
def preprocess(body: PreprocessIn, request: Request, ctx: Importer, db: DB, settings: Config):
    v = input_version(db, ctx.project, body.dataset_version_id)
    if body.aoi is not None:
        resolve_aoi(db, ctx.project, body.aoi.model_dump(mode="json", exclude_none=True))
    params = body.model_dump(mode="json", exclude_none=True)
    job = start_job(db, settings, ctx, request, job_type="preprocess", params=params,
                    inputs=[version_ref(v)])
    return job_out(job)


@router.get("/jobs")
def list_jobs(ctx: Reader, db: DB, job_type: str | None = None, status_: str | None =
              Query(default=None, alias="status"),
              limit: Annotated[int, Query(ge=1, le=200)] = 50):
    q = select(ProcessingJob).where(ProcessingJob.project_id == ctx.project.id)
    if job_type:
        q = q.where(ProcessingJob.job_type == job_type)
    if status_:
        q = q.where(ProcessingJob.status == status_)
    return [job_out(j) for j in db.scalars(q.order_by(ProcessingJob.created_at.desc())
                                           .limit(limit))]


def _job(db, ctx: ProjectContext, job_id: uuid.UUID) -> ProcessingJob:
    job = db.get(ProcessingJob, job_id)
    if job is None or job.project_id != ctx.project.id:
        raise NotFoundError("Job not found")
    return job


def _may_control(ctx: ProjectContext, job: ProcessingJob) -> None:
    if job.created_by_id != ctx.auth.user.id and not has_permission(
            ctx.role, Permission.PROJECT_UPDATE):
        raise ForbiddenError("Only the job's creator or a project manager can control it")


@router.get("/jobs/{job_id}")
def get_job(job_id: uuid.UUID, ctx: Reader, db: DB):
    return job_out(_job(db, ctx, job_id))


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: uuid.UUID, request: Request, ctx: Reader, db: DB):
    job = _job(db, ctx, job_id)
    _may_control(ctx, job)
    if job.status not in ("queued", "running"):
        raise ConflictError(f"Job is already {job.status}")
    job.cancel_requested = True
    if job.status == "queued":
        job.status = "cancelled"
    job.add_log("cancellation requested")
    audit.record(db, "processing.cancel", actor=ctx.auth.user, request=request,
                 entity_type="processing_job", entity_id=job.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id)
    db.commit()
    return job_out(job)


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_job(job_id: uuid.UUID, request: Request, ctx: Reader, db: DB, settings: Config):
    """Re-run a failed or cancelled job with the same parameters and inputs."""
    job = _job(db, ctx, job_id)
    _may_control(ctx, job)
    if job.status not in ("failed", "cancelled"):
        raise ConflictError(f"Only failed or cancelled jobs can be retried (job is {job.status})")
    job.status, job.error, job.progress, job.cancel_requested = "queued", None, 0.0, False
    job.attempts, job.finished_at = 0, None
    job.add_log("retry requested")
    audit.record(db, "processing.retry", actor=ctx.auth.user, request=request,
                 entity_type="processing_job", entity_id=job.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id)
    db.commit()
    factory = sessionmaker(bind=db.get_bind(), autoflush=False, expire_on_commit=False)
    jobs.submit(job.id, settings, factory)
    db.expire_all()
    return job_out(db.get(ProcessingJob, job.id))


# ---- dataset quality and missing data (read-only) -------------------------------------


qa_router = APIRouter(prefix="/datasets/{dataset_id}/versions/{version_id}", tags=["processing"])


def _readable_version(db, auth, dataset_id, version_id):
    ds = get_readable(db, auth, dataset_id)
    v = next((x for x in ds.versions if x.id == version_id), None)
    if v is None:
        raise NotFoundError("Dataset version not found")
    return ds, v


@qa_router.get("/quality")
def quality(dataset_id: uuid.UUID, version_id: uuid.UUID, auth: Auth, db: DB):
    ds, v = _readable_version(db, auth, dataset_id, version_id)
    stored = (v.metadata_ or {}).get("quality")
    return stored or score_version(version_out(v), ds.kind)


@qa_router.get("/missing-data")
def missing_data(dataset_id: uuid.UUID, version_id: uuid.UUID, auth: Auth, db: DB,
                 settings: Config, project_id: uuid.UUID | None = None):
    """NoData regions (rasters), null attributes (vectors) or date gaps (series).
    With project_id, rasters are assessed inside that project's study area."""
    ds, v = _readable_version(db, auth, dataset_id, version_id)
    store = ObjectStore(settings.storage_dir)
    path = store.resolve(v.storage_uri)
    aoi = None
    if project_id:
        aoi, _ = resolve_aoi(db, load_project(db, auth, project_id,
                                              Permission.PROJECT_READ).project, None)
    if v.file_format in ("geotiff", "netcdf"):
        regions, frac = raster_ops.nodata_regions(path, aoi)
        return {"type": "raster", "nodata_fraction": round(frac, 4), "nodata_regions": regions,
                "assessed_within": "project study area" if aoi is not None else "full extent"}
    if v.file_format == "csv":
        kind = ds.kind if ds.kind in (DataKind.RAINFALL, DataKind.GROUNDWATER) else None
        if kind is None:
            raise ValidationAppError("Missing-data detection for CSV supports rainfall and "
                                     "groundwater")
        mapping = dict((v.metadata_ or {}).get("mapping") or {})
        with tempfile.TemporaryDirectory() as tmp:
            rep = vector_ops.process_table(path, Path(tmp) / "x.csv", mapping=mapping,
                                           kind=kind, aoi_4326=None, from_unit=None,
                                           to_unit="mm" if kind == "rainfall" else "m",
                                           dedupe=True, station_col=None)
        return {"type": "series", "series": rep["series"],
                "rejected_rows": rep["input_rows_rejected"]}
    gdf = gpd.read_file(gdal_path(store, v), engine="pyogrio")
    return {"type": "vector", "features": len(gdf),
            "null_attributes": {c: int(gdf[c].isna().sum()) for c in gdf.columns
                                if c != "geometry" and int(gdf[c].isna().sum())},
            "empty_geometries": int(gdf.geometry.is_empty.sum() + gdf.geometry.isna().sum())}
