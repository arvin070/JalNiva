"""M27 budget-constrained portfolio optimisation and the Cost Optimization Agent."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agents import cost_optimization
from app.agents.base import AgentContext
from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.models.hydro import AnalysisResult
from app.portfolio import service as svc
from app.processing.jobs import params_hash, software_versions
from app.services import audit

router = APIRouter(prefix="/projects/{project_id}", tags=["portfolio optimisation"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Officer = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_UPDATE))]


class Budget(BaseModel):
    value: float = Field(ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    source: str = Field(min_length=3, description="Allocation order / scheme reference")


class Village(BaseModel):
    households: float = Field(ge=0)
    source: str = Field(min_length=3)


class ServiceArea(BaseModel):
    villages: list[str] = Field(default_factory=list)
    source: str = Field(min_length=3)


class OptimizeIn(BaseModel):
    budget: Budget
    budget_basis: Literal["capital", "lifecycle_pv"] = "capital"
    cost_scenario: Literal["expected", "high"] = "expected"
    benefit_scenario: str | None = Field(default=None, description=(
        "M21 water-balance scenario; default dependable_75pct when present"))
    benefit_metric: Literal["captured_m3", "recharge_m3"] = "captured_m3"
    conservation_target_m3: float | None = Field(default=None, ge=0)
    min_cost_share_of_max: float = Field(default=0.8, gt=0, le=1, description=(
        "Target for the minimum-cost portfolio when no conservation target is given"))
    priority_villages: list[str] = Field(default_factory=list)
    priority_mode: Literal["prefer", "require"] = "prefer"
    priority_weight: float = Field(default=2.0, ge=1)
    villages: dict[str, Village] = Field(default_factory=dict)
    service_areas: dict[str, ServiceArea] = Field(default_factory=dict,
                                                  description="candidate_id → villages")
    must_include: list[uuid.UUID] = Field(default_factory=list, description="design ids")
    must_exclude: list[uuid.UUID] = Field(default_factory=list)
    max_sites: int | None = Field(default=None, ge=1)
    allowed_feasibility: list[str] | None = None
    max_environmental_risk: float | None = Field(default=None, ge=0, le=1)
    min_land_feasibility: float | None = Field(default=None, ge=0, le=1)
    max_cost_per_m3: float | None = Field(default=None, ge=0)
    allow_demonstration_costs: bool = False
    require_complete_costs: bool = True
    design_ids: list[uuid.UUID] | None = None
    scenario_result_id: uuid.UUID | None = None
    weights: dict[str, float] = Field(default_factory=dict)


@router.post("/portfolio/optimize")
def optimize(body: OptimizeIn, request: Request, ctx: Officer, db: DB):
    """Compare all reviewed alternatives and build minimum-cost, maximum-benefit and
    balanced portfolios within the budget. The run is stored."""
    p = svc.validate_params(body.model_dump(mode="json"))
    result = svc.run(db, ctx.project, p)
    row = AnalysisResult(project_id=ctx.project.id, kind=svc.KIND, params=p,
                         params_hash=params_hash(svc.KIND, p, []),
                         inputs=[{"design_id": a["id"], "sources": a["sources"]}
                                 for a in result["alternatives"]],
                         result=result, software=software_versions(),
                         created_by_id=ctx.auth.user.id)
    db.add(row)
    db.flush()
    audit.record(db, "portfolio.optimize", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"budget": p["budget"], "eligible": sum(
                     a["eligible"] for a in result["alternatives"]),
                     "selected": {k: v.get("selected_ids") for k, v in
                                  result.get("portfolios", {}).items()}})
    db.commit()
    return {"id": str(row.id), **result}


@router.get("/portfolio/runs")
def list_runs(ctx: Reader, db: DB):
    return [{"id": str(r.id), "created_at": r.created_at.isoformat(),
             "budget": r.params.get("budget"), "label": r.result.get("label"),
             "portfolios": {k: {"status": v.get("status"), "total_cost": v.get("total_cost"),
                                "water_conserved_m3": v.get("water_conserved_m3")}
                            for k, v in r.result.get("portfolios", {}).items()}}
            for r in db.scalars(select(AnalysisResult).where(
                AnalysisResult.project_id == ctx.project.id,
                AnalysisResult.kind == svc.KIND).order_by(AnalysisResult.created_at.desc()))]


@router.get("/portfolio/runs/{run_id}")
def get_run(run_id: uuid.UUID, ctx: Reader, db: DB):
    r = db.get(AnalysisResult, run_id)
    if r is None or r.project_id != ctx.project.id or r.kind != svc.KIND:
        raise NotFoundError("Portfolio run not found")
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), "params": r.params,
            **r.result}


class AgentCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/agents/cost-optimization")
def describe_agent(ctx: Reader):
    return cost_optimization.agent.describe()


@router.post("/agents/cost-optimization")
def call_agent(body: AgentCall, ctx: Reader, db: DB, settings: Config):
    return cost_optimization.agent.call(
        AgentContext(db, ctx.project.id, ctx.auth.user.id, settings), body.tool, body.arguments)
