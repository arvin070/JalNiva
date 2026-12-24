"""M13 MCDA APIs: defaults, AHP weights, TOPSIS runs and recalculation with new weights."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, model_validator

from app.api.deps import DB, Auth, ProjectContext, require_project
from app.api.v1.endpoints.recommendations import load_candidates
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.mcda import methods
from app.mcda import service as svc
from app.models.hydro import AnalysisResult
from app.processing.jobs import params_hash, software_versions
from app.services import audit

router = APIRouter(tags=["multi-criteria analysis"])
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]


@router.get("/mcda/defaults")
def defaults(auth: Auth):
    return {"weights": svc.DEFAULT_WEIGHTS, "weights_status": "provisional",
            "label": svc.PROVISIONAL,
            "criteria": {k: {"direction": d, "description": desc, "source": src}
                         for k, (d, desc, src) in svc.CRITERIA.items()},
            "ahp_random_index": methods.RANDOM_INDEX, "max_consistency_ratio": 0.10}


class AHPIn(BaseModel):
    criteria: list[str] = Field(min_length=2, max_length=15)
    matrix: list[list[float]]


@router.post("/mcda/ahp")
def ahp(body: AHPIn, auth: Auth):
    return methods.ahp(body.matrix, body.criteria)


class WeightSpec(BaseModel):
    weights: dict[str, float] | None = None
    ahp: AHPIn | None = None
    max_consistency_ratio: float = Field(default=0.10, gt=0, le=1)

    @model_validator(mode="after")
    def _one(self) -> "WeightSpec":
        if self.weights is not None and self.ahp is not None:
            raise ValueError("give weights or ahp, not both")
        return self


class RunIn(WeightSpec):
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    normalization: Literal["vector", "minmax"] = "vector"
    criterion_values: dict[str, dict[str, float]] = Field(default_factory=dict)
    criterion_sources: dict[str, str] = Field(default_factory=dict)
    min_coverage: float = Field(default=0.6, gt=0, le=1)
    sensitivity_pct: float = Field(default=20.0, gt=0, le=90)
    exclusions: dict[str, Any] = Field(default_factory=dict)


def _weights(spec: WeightSpec) -> tuple[dict[str, float], dict[str, Any]]:
    if spec.ahp is not None:
        a = methods.ahp(spec.ahp.matrix, spec.ahp.criteria)
        if a["consistency_ratio"] > spec.max_consistency_ratio:
            raise ValidationAppError(
                f"AHP consistency ratio {a['consistency_ratio']:.3f} exceeds "
                f"{spec.max_consistency_ratio}; revise the pairwise judgements", details=a)
        return a["weights"], {"source": "ahp", "status": "user_defined", "ahp": a}
    if spec.weights is not None:
        return spec.weights, {"source": "direct", "status": "user_defined"}
    return dict(svc.DEFAULT_WEIGHTS), {"source": "default", "status": "provisional",
                                       "label": svc.PROVISIONAL}


def _execute(db, ctx, body: RunIn, request, parent: str | None = None) -> dict:
    weights, wmeta = _weights(body)
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    res = svc.run(db, cands, weights=weights, user_values=body.criterion_values,
                  user_sources=body.criterion_sources, normalization=body.normalization,
                  min_coverage=body.min_coverage, sensitivity_pct=body.sensitivity_pct,
                  exclusion_cfg=body.exclusions)
    result = {"weights": wmeta | {"values": weights}, **res, "recalculated_from": parent}
    if wmeta["status"] == "provisional":
        result["warnings"] = [svc.PROVISIONAL, *res["warnings"]]
    params = body.model_dump(mode="json")
    row = AnalysisResult(project_id=ctx.project.id, kind="mcda", params=params,
                         params_hash=params_hash("mcda", params, []),
                         inputs=[{"candidate_id": str(c.id)} for c in cands], result=result,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "mcda.run", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"weights_source": wmeta["source"], "parent": parent})
    db.commit()
    return {"id": str(row.id), **result}


@router.post("/projects/{project_id}/mcda/run")
def run_mcda(body: RunIn, request: Request, ctx: Siter, db: DB):
    return _execute(db, ctx, body, request)


def _result(db, ctx, rid) -> AnalysisResult:
    r = db.get(AnalysisResult, rid)
    if r is None or r.project_id != ctx.project.id or r.kind != "mcda":
        raise NotFoundError("MCDA result not found")
    return r


@router.get("/projects/{project_id}/mcda/{result_id}")
def get_mcda(result_id: uuid.UUID, ctx: Reader, db: DB):
    r = _result(db, ctx, result_id)
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), "params": r.params,
            **r.result}


@router.post("/projects/{project_id}/mcda/{result_id}/recalculate")
def recalculate(result_id: uuid.UUID, body: WeightSpec, request: Request, ctx: Siter, db: DB):
    """Same candidates, values and options as a stored run, with new weights."""
    prev = _result(db, ctx, result_id)
    params = {**prev.params, "weights": body.weights,
              "ahp": body.ahp.model_dump() if body.ahp else None,
              "max_consistency_ratio": body.max_consistency_ratio}
    return _execute(db, ctx, RunIn(**params), request, parent=str(prev.id))
