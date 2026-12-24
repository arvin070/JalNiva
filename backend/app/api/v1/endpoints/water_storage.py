"""M21 water storage and recharge estimation APIs."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.recommendations import load_candidates
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.ingest.storage import ObjectStore
from app.models.hydro import AnalysisResult
from app.processing.jobs import params_hash, software_versions
from app.services import audit
from app.water_storage import service

router = APIRouter(prefix="/projects/{project_id}/water-storage", tags=["water storage"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]

NOTICE = ("Planning estimates of storage, runoff and recharge. Not a design, a yield "
          "guarantee or a water-allocation basis.")


class Sourced(BaseModel):
    value: float = Field(ge=0)
    source: str = Field(min_length=3)


class Evaporation(BaseModel):
    monthly: dict[int, float] = Field(description="month (1–12) → open-water evaporation "
                                                  "mm/day")
    source: str = Field(min_length=3)


class PerCandidate(BaseModel):
    design_id: uuid.UUID | None = None
    dead_storage_depth_m: Sourced | None = None
    percolation_mm_day: Sourced | None = None
    infiltration_reduction_factor: Sourced | None = None


class EstimateIn(BaseModel):
    flow_job_id: uuid.UUID
    dem_version_id: uuid.UUID | None = None
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    runoff_result_id: uuid.UUID | None = None
    dem_vertical_error_m: Sourced | None = None
    evaporation_mm_day: Evaporation | None = None
    per_candidate: dict[str, PerCandidate] = Field(default_factory=dict)


@router.post("/estimate")
def estimate(body: EstimateIn, request: Request, ctx: Siter, db: DB, settings: Config):
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    params = body.model_dump(mode="json", exclude_none=True)
    result = service.estimate(db, ObjectStore(settings.storage_dir), ctx.project, cands, params)
    result["notice"] = NOTICE
    counts: dict[str, int] = {}
    for r in result["candidates"].values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    result["status_counts"] = counts
    row = AnalysisResult(project_id=ctx.project.id, kind="water_storage", params=params,
                         params_hash=params_hash("water_storage", params, []),
                         inputs=[{"candidate_id": str(c.id)} for c in cands], result=result,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "water_storage.estimate", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details=counts)
    db.commit()
    return {"id": str(row.id), **result}


def _latest(db, ctx, rid) -> AnalysisResult:
    q = select(AnalysisResult).where(AnalysisResult.project_id == ctx.project.id,
                                     AnalysisResult.kind == "water_storage")
    if rid:
        q = q.where(AnalysisResult.id == rid)
    r = db.scalar(q.order_by(AnalysisResult.created_at.desc()))
    if r is None:
        raise NotFoundError("No water storage estimate; run /water-storage/estimate")
    return r


@router.get("/latest")
def latest(ctx: Reader, db: DB):
    """Summary of the newest estimate: candidates with their status (no geometry)."""
    r = _latest(db, ctx, None)
    return {"id": str(r.id), "created_at": r.created_at.isoformat(),
            "candidates": [{"candidate_id": k, "candidate_code": v["candidate_code"],
                            "structure_type": v["structure_type"], "status": v["status"],
                            "gross_m3": (v.get("storage") or {}).get("gross_m3")}
                           for k, v in r.result["candidates"].items()]}


@router.get("/results/{result_id}")
def get_result(result_id: uuid.UUID, ctx: Reader, db: DB):
    r = _latest(db, ctx, result_id)
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), **r.result}


@router.get("/candidates/{candidate_id}")
def candidate(candidate_id: uuid.UUID, ctx: Reader, db: DB, result_id: uuid.UUID | None = None,
              include_geometry: bool = False) -> dict[str, Any]:
    r = _latest(db, ctx, result_id)
    row = r.result["candidates"].get(str(candidate_id))
    if row is None:
        raise NotFoundError("Candidate not in this estimate")
    row = dict(row)
    if not include_geometry and row.get("affected_land"):
        row["affected_land"] = {k: v for k, v in row["affected_land"].items()
                                if not k.endswith("_geojson")}
    return {"result_id": str(r.id), **row, "assumptions": r.result["assumptions"],
            "limitations_general": r.result["limitations"], "notice": r.result["notice"]}


@router.get("/candidates/{candidate_id}/overlay.geojson")
def overlay(candidate_id: uuid.UUID, ctx: Reader, db: DB, result_id: uuid.UUID | None = None):
    """Inundation at full supply and its upper uncertainty extent, for map display."""
    r = _latest(db, ctx, result_id)
    row = r.result["candidates"].get(str(candidate_id)) or {}
    al = row.get("affected_land")
    if not al:
        raise NotFoundError("No inundation overlay for this candidate")
    feats = [{"type": "Feature", "geometry": al[k],
              "properties": {"layer": name, "candidate_code": row["candidate_code"],
                             "result_id": str(r.id)}}
             for k, name in (("upper_range_geojson", "upper_uncertainty_extent"),
                             ("inundation_geojson", "full_supply_inundation"))]
    return {"type": "FeatureCollection", "features": feats}
