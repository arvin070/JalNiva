"""M15 hazard screening APIs."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.recommendations import load_candidates
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.hazards import screening as hz
from app.hazards import service
from app.ingest.storage import ObjectStore
from app.models.hydro import AnalysisResult
from app.processing.jobs import params_hash, software_versions
from app.services import audit

router = APIRouter(prefix="/projects/{project_id}/hazards", tags=["hazard screening"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]


@router.get("/config")
def config(ctx: Reader):
    return {"hazards": hz.HAZARDS, "defaults": hz.DEFAULTS, "investigations": hz.INVESTIGATIONS,
            "rule": "Missing evidence gives 'unknown', never 'low'."}


class ScreenIn(BaseModel):
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    flow_job_id: uuid.UUID | None = None
    dem_version_id: uuid.UUID | None = None
    lulc: dict[str, Any] | None = None
    station_id: str | None = None
    rainfall_dataset_version_id: uuid.UUID | None = None
    stream_threshold_km2: float = Field(default=0.5, gt=0)
    thresholds: dict[str, Any] = Field(default_factory=dict)


@router.post("/screen")
def screen(body: ScreenIn, request: Request, ctx: Siter, db: DB, settings: Config):
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    params = body.model_dump(mode="json", exclude_none=True)
    res = service.screen(db, ObjectStore(settings.storage_dir), ctx.project, cands, params)
    row = AnalysisResult(project_id=ctx.project.id, kind="hazard_screening", params=params,
                         params_hash=params_hash("hazards", params, []),
                         inputs=[{"candidate_id": str(c.id)} for c in cands], result=res,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "hazards.screen", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details={"candidates": len(cands)})
    db.commit()
    return {"id": str(row.id), **res}


@router.get("/{result_id}")
def get_screening(result_id: uuid.UUID, ctx: Reader, db: DB):
    r = db.get(AnalysisResult, result_id)
    if r is None or r.project_id != ctx.project.id or r.kind != "hazard_screening":
        raise NotFoundError("Hazard screening not found")
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), **r.result}
