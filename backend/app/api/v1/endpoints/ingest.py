"""M04 data acquisition: dataset creation, uploads, source downloads, jobs, file access."""

import json
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, File, Form, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from geoalchemy2.shape import to_shape
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.api.deps import DB, Auth, Config, load_project
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.geo.geometry import parse_bbox
from app.ingest import http
from app.ingest.formats import ALLOWED_FORMATS, DEFAULT_UNITS, RESTRICTED_KINDS, DataKind
from app.ingest.sources import ADAPTERS, CopernicusDataSpace, get_adapter
from app.ingest.study_area import DEFAULT_STUDY_AREA, STUDY_AREAS
from app.models.geo import Dataset, DatasetVersion
from app.models.ingest import IngestJob
from app.models.project import Project
from app.services import audit
from app.services import ingest as svc
from app.services.datasets import dataset_out, get_importable, get_readable, version_out

router = APIRouter(tags=["data acquisition"])


# ---- discovery --------------------------------------------------------------------------


@router.get("/ingest/formats")
def formats(auth: Auth):
    return {kind.value: {"formats": sorted(f.value for f in fmts),
                         "default_units": DEFAULT_UNITS.get(kind),
                         "restricted": kind in RESTRICTED_KINDS}
            for kind, fmts in ALLOWED_FORMATS.items()}


@router.get("/ingest/sources")
def sources(auth: Auth, settings: Config):
    return [a.describe(settings) for a in ADAPTERS.values()]


@router.get("/ingest/study-areas")
def study_areas(auth: Auth):
    return [s.as_dict() for s in STUDY_AREAS.values()]


# ---- datasets ---------------------------------------------------------------------------


class DatasetIn(BaseModel):
    project_id: uuid.UUID | None = None
    slug: str = Field(min_length=2, max_length=120, pattern=r"^[a-z0-9][a-z0-9-]*$")
    name: str = Field(min_length=2, max_length=200)
    kind: DataKind
    description: str | None = Field(default=None, max_length=5000)
    source_name: str = Field(min_length=2, max_length=200)
    source_url: str | None = Field(default=None, max_length=1000)
    license: str | None = Field(default=None, max_length=200)
    attribution: str | None = Field(default=None, max_length=500)
    is_demo: bool = False
    is_restricted: bool = False


@router.post("/datasets", status_code=status.HTTP_201_CREATED)
def create_dataset(body: DatasetIn, request: Request, auth: Auth, db: DB):
    project = None
    if body.project_id is None:
        if not auth.user.is_platform_admin:
            raise ForbiddenError("Only platform administrators create shared reference data")
    else:
        project = load_project(db, auth, body.project_id, Permission.DATASET_IMPORT).project
    scope = (Dataset.project_id.is_(None) if body.project_id is None
             else Dataset.project_id == body.project_id)
    if db.scalar(select(Dataset.id).where(scope, Dataset.slug == body.slug)):
        raise ConflictError(f"Dataset slug '{body.slug}' already exists here")
    ds = Dataset(**body.model_dump(), created_by_id=auth.user.id)
    if body.kind in RESTRICTED_KINDS:
        ds.is_restricted = True
    db.add(ds)
    db.flush()
    audit.record(db, "dataset.create", actor=auth.user, request=request, entity_type="dataset",
                 entity_id=ds.id, project_id=body.project_id,
                 organization_id=project.organization_id if project else None,
                 details={"kind": ds.kind, "is_demo": ds.is_demo,
                          "is_restricted": ds.is_restricted})
    db.commit()
    db.refresh(ds)
    return dataset_out(ds)


def _org_of(db, ds: Dataset):
    return db.get(Project, ds.project_id).organization_id if ds.project_id else None


@router.post("/datasets/{dataset_id}/upload", status_code=status.HTTP_201_CREATED)
def upload(
    dataset_id: uuid.UUID, request: Request, auth: Auth, db: DB, settings: Config,
    file: Annotated[UploadFile, File()],
    source: Annotated[str | None, Form(description="adapter id that supplied the file")] = None,
    acquired_at: Annotated[datetime | None, Form()] = None,
    units: Annotated[str | None, Form(max_length=60)] = None,
    confidence: Annotated[float | None, Form(ge=0, le=1)] = None,
    positional_accuracy_m: Annotated[float | None, Form(ge=0)] = None,
    quality_notes: Annotated[str | None, Form(max_length=5000)] = None,
    authorization_reference: Annotated[str | None, Form(max_length=300)] = None,
    variable: Annotated[str | None, Form(max_length=100)] = None,
    csv_mapping: Annotated[str | None, Form(description='JSON, e.g. {"value": "rain"}')] = None,
):
    ds = get_importable(db, auth, dataset_id)
    if ds.kind in RESTRICTED_KINDS and not authorization_reference:
        raise ValidationAppError(
            "Cadastral records need authorization_reference: the order, letter or agreement "
            "under which they were provided")
    adapter = get_adapter(source) if source else None
    try:
        mapping = json.loads(csv_mapping) if csv_mapping else None
    except json.JSONDecodeError as exc:
        raise ValidationAppError("csv_mapping must be JSON") from exc

    store = svc.store_for(settings)
    obj = store.put_stream(file.file, file.filename or "upload.bin",
                           settings.max_upload_mb * 1024 * 1024)
    version, created = svc.create_version(
        db, store, ds, obj, method="upload", user_id=auth.user.id,
        provided={"acquired_at": acquired_at,
                  "units": units or DEFAULT_UNITS.get(DataKind(ds.kind)),
                  "confidence": confidence, "positional_accuracy_m": positional_accuracy_m,
                  "quality_notes": quality_notes,
                  "authorization_reference": authorization_reference},
        options={"variable": variable, "csv_mapping": mapping},
        extra_metadata={"source_adapter": adapter.id, "source_attribution": adapter.attribution}
        if adapter else None,
    )
    job = IngestJob(job_type="upload", status="succeeded", source=source or "upload",
                    dataset_id=ds.id, dataset_version_id=version.id, project_id=ds.project_id,
                    params={"file_name": obj.file_name}, progress=1.0,
                    result={"version": version.version, "created": created,
                            "checksum_sha256": obj.sha256},
                    created_by_id=auth.user.id, started_at=version.created_at,
                    finished_at=version.created_at)
    job.add_log("uploaded and inspected" if created else "unchanged: identical content")
    db.add(job)
    audit.record(db, "dataset.upload", actor=auth.user, request=request,
                 entity_type="dataset_version", entity_id=version.id, project_id=ds.project_id,
                 organization_id=_org_of(db, ds),
                 details={"dataset_id": str(ds.id), "version": version.version,
                          "created": created, "sha256": obj.sha256, "bytes": obj.size_bytes})
    db.commit()
    return {"created": created, "version": version_out(version), "job_id": str(job.id)}


# ---- download jobs ----------------------------------------------------------------------


class DownloadIn(BaseModel):
    dataset_id: uuid.UUID
    source: str
    product: str
    bbox: list[float] | None = Field(default=None, min_length=4, max_length=4)
    params: dict[str, Any] = Field(default_factory=dict)


def _job_out(job: IngestJob) -> dict:
    return {c.key: getattr(job, c.key) for c in job.__table__.columns}


@router.post("/ingest/jobs", status_code=status.HTTP_202_ACCEPTED)
def start_download(body: DownloadIn, request: Request, background: BackgroundTasks,
                   auth: Auth, db: DB, settings: Config):
    ds = get_importable(db, auth, body.dataset_id)
    adapter = get_adapter(body.source)
    product = adapter.product(body.product)
    if product.kind.value != ds.kind:
        raise ValidationAppError(f"{adapter.id}/{product.id} provides {product.kind.value}, "
                                 f"but the dataset is {ds.kind}")
    state = adapter.status(settings)
    if adapter.mode == "search" or not state["available"]:
        raise ValidationAppError(f"{adapter.name} cannot download automatically",
                                 details={"status": state, "note": adapter.terms_note})

    if body.bbox:
        bbox = parse_bbox(",".join(str(v) for v in body.bbox))
        extent_source = "request"
    elif ds.project_id and db.get(Project, ds.project_id).study_area is not None:
        bbox = to_shape(db.get(Project, ds.project_id).study_area).bounds
        extent_source = "project_study_area"
    else:
        bbox = DEFAULT_STUDY_AREA.request_bbox
        extent_source = f"study_area:{DEFAULT_STUDY_AREA.key}"

    job = IngestJob(job_type="download", status="queued", source=adapter.id,
                    product=product.id, dataset_id=ds.id, project_id=ds.project_id,
                    params={**body.params, "bbox": list(bbox), "extent_source": extent_source},
                    created_by_id=auth.user.id)
    job.add_log(f"queued ({extent_source})")
    db.add(job)
    db.flush()
    audit.record(db, "ingest.download_start", actor=auth.user, request=request,
                 entity_type="ingest_job", entity_id=job.id, project_id=ds.project_id,
                 organization_id=_org_of(db, ds),
                 details={"source": adapter.id, "product": product.id, "bbox": list(bbox)})
    db.commit()
    factory = sessionmaker(bind=db.get_bind(), autoflush=False, expire_on_commit=False)
    background.add_task(svc.run_download_job, job.id, settings, factory)
    return _job_out(job)


@router.get("/ingest/jobs")
def list_jobs(auth: Auth, db: DB, dataset_id: uuid.UUID | None = None,
              limit: Annotated[int, Query(ge=1, le=200)] = 50):
    if dataset_id is None:
        raise ValidationAppError("dataset_id is required")
    get_readable(db, auth, dataset_id)
    jobs = db.scalars(select(IngestJob).where(IngestJob.dataset_id == dataset_id)
                      .order_by(IngestJob.created_at.desc()).limit(limit))
    return [_job_out(j) for j in jobs]


@router.get("/ingest/jobs/{job_id}")
def get_job(job_id: uuid.UUID, auth: Auth, db: DB):
    job = db.get(IngestJob, job_id)
    if job is None:
        raise NotFoundError("Job not found")
    get_readable(db, auth, job.dataset_id)  # same visibility as its dataset
    return _job_out(job)


@router.get("/ingest/sources/copernicus_dataspace/search")
def search_sentinel2(auth: Auth, settings: Config,
                     bbox: str | None = None, start: str | None = None, end: str | None = None,
                     max_cloud_pct: Annotated[float, Query(ge=0, le=100)] = 30,
                     limit: Annotated[int, Query(ge=1, le=50)] = 20):
    box = parse_bbox(bbox) or DEFAULT_STUDY_AREA.request_bbox
    adapter: CopernicusDataSpace = ADAPTERS["copernicus_dataspace"]  # type: ignore[assignment]
    with http.client_factory(settings) as client:
        products = adapter.search(client, box, {"start": start, "end": end,
                                                "max_cloud_pct": max_cloud_pct, "limit": limit})
    return {"bbox": list(box), "products": products, "note": adapter.terms_note}


# ---- stored files and feature loading --------------------------------------------------


def _version(db, ds: Dataset, version_id: uuid.UUID) -> DatasetVersion:
    v = db.get(DatasetVersion, version_id)
    if v is None or v.dataset_id != ds.id:
        raise NotFoundError("Dataset version not found")
    return v


@router.get("/datasets/{dataset_id}/versions/{version_id}/file")
def download_file(dataset_id: uuid.UUID, version_id: uuid.UUID, request: Request, auth: Auth,
                  db: DB, settings: Config):
    ds = get_readable(db, auth, dataset_id)
    v = _version(db, ds, version_id)
    path = svc.stored_path(svc.store_for(settings), v)
    if not path.exists():
        raise NotFoundError("Stored file is missing")
    if ds.is_restricted:
        audit.record(db, "dataset.file_access", actor=auth.user, request=request,
                     entity_type="dataset_version", entity_id=v.id, project_id=ds.project_id,
                     organization_id=_org_of(db, ds))
        db.commit()
    return FileResponse(path, filename=v.file_name, headers={
        "X-Checksum-SHA256": v.checksum_sha256 or "", "Cache-Control": "private, no-store"})


class LoadIn(BaseModel):
    target: str = Field(
        pattern="^(administrative_boundaries|drainage_lines|hazard_zones|environmental_features"
                "|land_parcels)$")
    level: str | None = Field(default=None, max_length=30)
    name_field: str | None = Field(default=None, max_length=100)
    code_field: str | None = Field(default=None, max_length=100)
    order_field: str | None = Field(default=None, max_length=100)
    hazard_type: str | None = Field(default=None, max_length=40)
    type_field: str | None = Field(default=None, max_length=100)
    severity_field: str | None = Field(default=None, max_length=100)
    severity_map: dict[str, str] | None = None
    category: str | None = Field(default=None, max_length=40)
    category_field: str | None = Field(default=None, max_length=100)
    category_map: dict[str, str] | None = None
    legal_status_field: str | None = Field(default=None, max_length=100)
    parcel_fields: dict[str, str] | None = Field(
        default=None, description="survey_number, subdivision, village, taluk, district, "
                                  "land_classification, ownership_category, disputed, "
                                  "record_reference → source field names")
    owner_fields: list[str] = Field(default_factory=list)


@router.post("/datasets/{dataset_id}/versions/{version_id}/load")
def load_features(dataset_id: uuid.UUID, version_id: uuid.UUID, body: LoadIn, request: Request,
                  auth: Auth, db: DB, settings: Config):
    ds = get_importable(db, auth, dataset_id)
    v = _version(db, ds, version_id)
    store = svc.store_for(settings)
    if body.target == "administrative_boundaries":
        if ds.kind != DataKind.ADMINISTRATIVE_BOUNDARY or ds.project_id is not None:
            raise ValidationAppError("Boundaries load from a shared administrative_boundary "
                                     "dataset only")
        if not body.level or not body.name_field:
            raise ValidationAppError("level and name_field are required")
        result = svc.load_boundaries(db, store, v, level=body.level, name_field=body.name_field,
                                     code_field=body.code_field, user_id=auth.user.id)
        project_id = None
    elif body.target == "land_parcels":
        if ds.project_id is None:
            raise ValidationAppError("Cadastral parcels load into a project")
        project = load_project(db, auth, ds.project_id, Permission.GEODATA_WRITE).project
        result = svc.load_parcels(db, store, v, project, fields=body.parcel_fields or {},
                                  category_map=body.category_map or {},
                                  owner_fields=body.owner_fields, user_id=auth.user.id)
        project_id = project.id
    elif body.target == "environmental_features":
        if ds.kind != DataKind.ENVIRONMENTAL:
            raise ValidationAppError("Environmental features load from an environmental dataset")
        if not (body.category or body.category_field):
            raise ValidationAppError("Give category or category_field")
        project_id = ds.project_id
        if project_id is not None:
            load_project(db, auth, project_id, Permission.GEODATA_WRITE)
        result = svc.load_environmental(
            db, store, v, project_id, category=body.category, category_field=body.category_field,
            category_map=body.category_map, name_field=body.name_field,
            legal_status_field=body.legal_status_field, user_id=auth.user.id)
    elif body.target == "hazard_zones":
        if ds.kind != DataKind.HAZARD:
            raise ValidationAppError("Hazard zones load from a hazard dataset")
        if not (body.type_field or body.hazard_type):
            raise ValidationAppError("Give hazard_type or type_field")
        project_id = ds.project_id
        if project_id is not None:
            load_project(db, auth, project_id, Permission.GEODATA_WRITE)
        result = svc.load_hazards(db, store, v, project_id, type_field=body.type_field,
                                  hazard_type=body.hazard_type,
                                  severity_field=body.severity_field,
                                  severity_map=body.severity_map, user_id=auth.user.id)
    else:
        if ds.kind != DataKind.DRAINAGE or ds.project_id is None:
            raise ValidationAppError("Drainage lines load from a project drainage dataset")
        project = load_project(db, auth, ds.project_id, Permission.GEODATA_WRITE).project
        result = svc.load_drainage(db, store, v, project, name_field=body.name_field,
                                   order_field=body.order_field, user_id=auth.user.id)
        project_id = project.id
    audit.record(db, "dataset.load_features", actor=auth.user, request=request,
                 entity_type="dataset_version", entity_id=v.id, project_id=project_id,
                 organization_id=_org_of(db, ds), details={"target": body.target, **result})
    db.commit()
    return {"target": body.target, **result}
