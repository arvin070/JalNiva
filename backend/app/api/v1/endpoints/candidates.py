"""M11 candidate site APIs: generate, interactive GeoJSON layers, detail, summary, clusters."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import Response
from geoalchemy2.shape import to_shape
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.processing import job_out, start_job
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.geo.geometry import WGS84, parse_bbox
from app.ingest.storage import ObjectStore
from app.models.geo import CandidateSite, TerrainProduct
from app.models.processing import ProcessingJob
from app.siting import candidates as cs

router = APIRouter(prefix="/projects/{project_id}/candidates", tags=["candidate sites"])

Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]
TYPES = Literal["check_dam", "percolation_tank", "farm_pond", "recharge_structure"]


class GenerateIn(BaseModel):
    drainage_job_id: uuid.UUID | None = None
    dem_version_id: uuid.UUID | None = None
    watershed_job_id: uuid.UUID | None = None
    terrain_job_id: uuid.UUID | None = None
    groundwater_job_id: uuid.UUID | None = None
    runoff_result_id: uuid.UUID | None = None
    lulc: dict[str, Any] | None = Field(
        default=None, description='{"version_id": ..., "class_map": {"1": "agriculture"}, '
                                  '"field": "class"}; categories: ' + ", ".join(
                                      ("agriculture", "built_up", "water", "forest", "barren",
                                       "other")))
    structure_types: list[TYPES] | None = None
    rules: dict[str, dict[str, Any]] = Field(default_factory=dict)
    weights: dict[str, dict[str, float]] = Field(default_factory=dict)
    min_separation_m: dict[str, float] = Field(default_factory=dict)
    stream_spacing_m: float = Field(default=250.0, ge=30, le=5000)
    area_spacing_m: float = Field(default=150.0, ge=30, le=5000)
    dedupe_distance_m: float = Field(default=50.0, ge=0, le=1000)
    cluster_distance_m: float = Field(default=600.0, gt=0, le=10000)
    existing_structure_buffer_m: float = Field(default=200.0, ge=0, le=5000)
    hazard_exclude_severities: list[str] = ["high", "very_high"]
    max_candidates_per_type: int = Field(default=500, ge=1, le=5000)
    aoi: dict[str, Any] | None = None


@router.post("/generate", status_code=status.HTTP_202_ACCEPTED)
def generate(body: GenerateIn, request: Request, ctx: Siter, db: DB, settings: Config):
    if body.drainage_job_id is None and body.dem_version_id is None:
        raise ValidationAppError("Give drainage_job_id (stream + area candidates) or "
                                 "dem_version_id (area candidates only)")
    for t in body.rules:
        if t not in cs.TYPE_CODES:
            raise ValidationAppError(f"Unknown structure type in rules: {t}")
    for t, rules in body.rules.items():
        unknown = set(rules) - set(cs.DEFAULT_RULES[t])
        if unknown:
            raise ValidationAppError(f"Unknown rule keys for {t}: {sorted(unknown)}",
                                     details={"known": sorted(cs.DEFAULT_RULES[t])})
    return job_out(start_job(db, settings, ctx, request, job_type="candidates",
                             params=body.model_dump(mode="json", exclude_none=True), inputs=[]))


@router.get("/defaults")
def defaults(ctx: Reader):
    return {"rules": cs.DEFAULT_RULES, "weights": cs.DEFAULT_WEIGHTS,
            "min_separation_m": cs.DEFAULT_SEPARATION_M, "type_codes": cs.TYPE_CODES,
            "methods": cs.METHOD, "note": cs.NOTE}


def feature(c: CandidateSite, full: bool = False) -> dict[str, Any]:
    props = {"candidate_code": c.candidate_code, "structure_type": c.structure_type,
             "method": c.method, "status": c.status,
             "preliminary_suitability": c.suitability_score, "confidence": c.confidence,
             "cluster": c.cluster_code, "flags": c.flags, "elevation_m": c.elevation_m,
             "watershed_id": str(c.watershed_id) if c.watershed_id else None,
             "watershed": (c.rationale or {}).get("watershed", {}).get("code"),
             "factors": (c.indicators or {}).get("factors"),
             "is_demo": c.is_demo, "job_id": str(c.job_id) if c.job_id else None}
    if full:
        props["evidence"] = c.rationale
        props["indicators"] = c.indicators
        props["note"] = c.notes
    return {"type": "Feature", "id": str(c.id), "geometry": to_shape(c.geom).__geo_interface__,
            "properties": props}


def _job(db, ctx, job_id) -> ProcessingJob:
    j = db.get(ProcessingJob, job_id)
    if j is None or j.project_id != ctx.project.id or j.job_type != "candidates":
        raise NotFoundError("Candidate generation job not found")
    return j


@router.get("")
def layer(ctx: Reader, db: DB, job_id: uuid.UUID,
          structure_type: TYPES | None = None, min_score: float = 0,
          cluster: str | None = None, method: Literal["stream", "area"] | None = None,
          bbox: str | None = None, limit: Annotated[int, Query(ge=1, le=5000)] = 2000,
          offset: Annotated[int, Query(ge=0)] = 0):
    """Interactive candidate layer: filterable GeoJSON, highest indicator first."""
    _job(db, ctx, job_id)
    q = select(CandidateSite).where(CandidateSite.project_id == ctx.project.id,
                                    CandidateSite.job_id == job_id,
                                    func.coalesce(CandidateSite.suitability_score, 0) >= min_score)
    if structure_type:
        q = q.where(CandidateSite.structure_type == structure_type)
    if cluster:
        q = q.where(CandidateSite.cluster_code == cluster)
    if method:
        q = q.where(CandidateSite.method == method)
    box = parse_bbox(bbox)
    if box:
        q = q.where(func.ST_Intersects(CandidateSite.geom, func.ST_MakeEnvelope(*box, WGS84)))
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(CandidateSite.suitability_score.desc().nulls_last(),
                                 CandidateSite.candidate_code).offset(offset).limit(limit))
    return {"type": "FeatureCollection", "crs": "EPSG:4326", "total": total,
            "features": [feature(c) for c in rows], "note": cs.NOTE,
            "style_hint": {"color_by": "structure_type", "size_by": "preliminary_suitability"}}


@router.get("/summary")
def summary(ctx: Reader, db: DB, job_id: uuid.UUID):
    j = _job(db, ctx, job_id)
    return {"job_id": str(j.id), "status": j.status, **(j.outputs or {}), "warnings": j.warnings}


@router.get("/clusters")
def clusters(ctx: Reader, db: DB, settings: Config, job_id: uuid.UUID):
    _job(db, ctx, job_id)
    tp = db.scalar(select(TerrainProduct).where(TerrainProduct.job_id == job_id,
                                                TerrainProduct.product_type ==
                                                "candidate_clusters"))
    if tp is None:
        raise NotFoundError("Cluster layer not found")
    return Response(ObjectStore(settings.storage_dir).resolve(tp.raster_uri).read_bytes(),
                    media_type="application/geo+json")


@router.get("/{candidate_id}")
def detail(candidate_id: uuid.UUID, ctx: Reader, db: DB):
    c = db.get(CandidateSite, candidate_id)
    if c is None or c.project_id != ctx.project.id:
        raise NotFoundError("Candidate not found")
    return feature(c, full=True)
