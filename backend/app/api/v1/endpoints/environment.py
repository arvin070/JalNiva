"""M16 environmental screening APIs and the Environmental Risk Agent."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.agents import environmental_risk
from app.agents.base import AgentContext
from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.recommendations import load_candidates
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.environment import screening as env
from app.ingest.storage import ObjectStore
from app.models.hydro import AnalysisResult
from app.processing.jobs import params_hash, software_versions
from app.services import audit, rulesets

rulesets.register_validator("environmental_screening", env.validate_rules)

router = APIRouter(prefix="/projects/{project_id}", tags=["environmental screening"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]


class EnvIn(BaseModel):
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    flow_job_id: uuid.UUID | None = None
    dem_version_id: uuid.UUID | None = None
    rule_version: str | None = None
    footprint_radius_m: dict[str, float] = Field(default_factory=dict)
    water_height_m: dict[str, float] = Field(default_factory=dict)
    access_routes: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="candidate id → GeoJSON LineString (EPSG:4326)")


@router.post("/environment/screen")
def screen(body: EnvIn, request: Request, ctx: Siter, db: DB, settings: Config):
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    rules, meta = rulesets.resolve(db, "environmental_screening", body.rule_version)
    meta = {**meta, "effective_from": rules.get("effective_from")}
    params = body.model_dump(mode="json", exclude_none=True)
    res = env.screen(db, ObjectStore(settings.storage_dir), ctx.project, cands, rules, meta,
                     params)
    if meta["status"] != "approved":
        res["warnings"] = [f"Environmental rule set {meta['version']} is '{meta['status']}', "
                           "not reviewed"]
    row = AnalysisResult(project_id=ctx.project.id, kind="environmental_screening",
                         params=params, params_hash=params_hash("env", params, []),
                         inputs=[{"candidate_id": str(c.id)} for c in cands], result=res,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "environment.screen", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details={"candidates": len(cands)})
    db.commit()
    return {"id": str(row.id), **res}


@router.get("/environment/{result_id}")
def get_screening(result_id: uuid.UUID, ctx: Reader, db: DB):
    r = db.get(AnalysisResult, result_id)
    if r is None or r.project_id != ctx.project.id or r.kind != "environmental_screening":
        raise NotFoundError("Environmental screening not found")
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), **r.result}


class AgentCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/agents/environmental-risk")
def describe_agent(ctx: Reader):
    return environmental_risk.agent.describe()


@router.post("/agents/environmental-risk")
def call_agent(body: AgentCall, ctx: Reader, db: DB, settings: Config):
    return environmental_risk.agent.call(
        AgentContext(db, ctx.project.id, ctx.auth.user.id, settings), body.tool, body.arguments)
