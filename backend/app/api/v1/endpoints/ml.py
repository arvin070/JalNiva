"""M14 APIs: verified outcomes, model training, site ranking, Site Selection Agent."""

import tempfile
import uuid
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agents import site_selection
from app.agents.base import AgentContext
from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.recommendations import load_candidates
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.ingest.storage import ObjectStore
from app.ml import features as fx
from app.ml import ranking as rk
from app.ml import train as tr
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.models.ml import LABEL_ORIGINS, RankingModel, SiteOutcome
from app.processing.jobs import params_hash, software_versions
from app.services import audit

router = APIRouter(prefix="/projects/{project_id}", tags=["AI-assisted ranking"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]
Recorder = Annotated[ProjectContext, Depends(require_project(Permission.OUTCOME_RECORD))]


class OutcomeIn(BaseModel):
    candidate_site_id: uuid.UUID
    successful: bool
    label_origin: str
    verification_source: str = Field(min_length=10, max_length=2000,
                                     description="Document, inspection or record that shows "
                                                 "the outcome")
    performance_metric: str | None = None
    performance_value: float | None = None
    observed_from: date | None = None
    observed_to: date | None = None
    notes: str | None = None


@router.post("/outcomes", status_code=status.HTTP_201_CREATED)
def record_outcome(body: OutcomeIn, request: Request, ctx: Recorder, db: DB):
    """Record a verified real-world outcome. Labels from rules, scores or models are
    refused: they would teach the model to copy its own assumptions."""
    if body.label_origin not in LABEL_ORIGINS:
        raise ValidationAppError(
            "label_origin must be real-world evidence", details={
                "allowed": LABEL_ORIGINS,
                "refused": "rule-generated, score-derived or model-predicted labels"})
    c = db.get(CandidateSite, body.candidate_site_id)
    if c is None or c.project_id != ctx.project.id:
        raise NotFoundError("Candidate site not found")
    o = SiteOutcome(project_id=ctx.project.id, structure_type=c.structure_type,
                    verified_by_id=ctx.auth.user.id, is_demo=c.is_demo,
                    **body.model_dump())
    db.add(o)
    db.flush()
    audit.record(db, "outcome.record", actor=ctx.auth.user, request=request,
                 entity_type="site_outcome", entity_id=o.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"origin": o.label_origin, "successful": o.successful})
    db.commit()
    return {"id": str(o.id), "is_demo": o.is_demo, "label_origin": o.label_origin}


@router.get("/outcomes")
def list_outcomes(ctx: Reader, db: DB):
    rows = db.scalars(select(SiteOutcome).where(SiteOutcome.project_id == ctx.project.id))
    return [{"id": str(o.id), "candidate_site_id": str(o.candidate_site_id),
             "structure_type": o.structure_type, "successful": o.successful,
             "label_origin": o.label_origin, "verification_source": o.verification_source,
             "is_demo": o.is_demo, "verified_at": o.verified_at.isoformat()} for o in rows]


class TrainIn(BaseModel):
    algorithm: Literal["random_forest", "xgboost"] = "random_forest"
    block_size_m: float = Field(default=2000, gt=0)
    folds: int = Field(default=5, ge=2, le=10)
    min_labels: int = Field(default=40, ge=tr.MIN_LABELS_FLOOR)
    min_per_class: int = Field(default=10, ge=tr.MIN_PER_CLASS_FLOOR)
    allow_demo_labels: bool = False


@router.post("/models/train", status_code=status.HTTP_201_CREATED)
def train_model(body: TrainIn, request: Request, ctx: Siter, db: DB, settings: Config):
    outcomes = db.scalars(select(SiteOutcome).where(SiteOutcome.project_id == ctx.project.id)
                          ).all()
    if body.allow_demo_labels and settings.environment not in ("development", "test"):
        raise ForbiddenError("Demonstration labels can only be used in development/test")
    used = [o for o in outcomes if body.allow_demo_labels or not o.is_demo]
    if not used:
        raise ValidationAppError("No verified, non-demonstration outcome labels; the M13 "
                                 "ranking remains the baseline",
                                 details={"demo_labels_ignored": len(outcomes)})
    cands = {c.id: c for c in db.scalars(select(CandidateSite).where(
        CandidateSite.id.in_([o.candidate_site_id for o in used])))}
    rows = [fx.features_for(db, cands[o.candidate_site_id])[0] for o in used]
    y = np.array([int(o.successful) for o in used])
    tr.check_sufficient(y, body.min_labels, body.min_per_class)
    xy = np.array([fx.xy_metric(cands[o.candidate_site_id]) for o in used])
    out = tr.train(fx.matrix(rows), y, xy, algorithm=body.algorithm, block_m=body.block_size_m,
                   folds=body.folds)
    store = ObjectStore(settings.storage_dir)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / f"{body.algorithm}.joblib"
        p.write_bytes(out["model_bytes"])
        obj = store.put_file(p, p.name, 512 * 1024**2, area="processed")
    demo = any(o.is_demo for o in used)
    m = RankingModel(project_id=ctx.project.id, algorithm=body.algorithm, features=fx.FEATURES,
                     hyperparameters=tr.make_model(body.algorithm).get_params(),
                     metrics=out["metrics"], feature_importance=out["importance"],
                     training={**out["training"], "software": software_versions()},
                     labels_used=len(used), model_uri=store.uri(obj),
                     checksum_sha256=obj.sha256, trained_on_demo_data=demo,
                     created_by_id=ctx.auth.user.id)
    db.add(m)
    db.flush()
    audit.record(db, "model.train", actor=ctx.auth.user, request=request,
                 entity_type="ranking_model", entity_id=m.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"algorithm": m.algorithm, "labels": m.labels_used, "demo": demo})
    db.commit()
    return model_out(m)


def model_out(m: RankingModel) -> dict[str, Any]:
    return {"id": str(m.id), "algorithm": m.algorithm, "labels_used": m.labels_used,
            "metrics": m.metrics, "feature_importance": m.feature_importance,
            "training": {k: v for k, v in m.training.items() if k != "software"},
            "trained_on_demo_data": m.trained_on_demo_data,
            "warning": ("TRAINED ON DEMONSTRATION LABELS — for testing only, not evidence of "
                        "real-world performance.") if m.trained_on_demo_data else None,
            "created_at": m.created_at.isoformat()}


@router.get("/models")
def list_models(ctx: Reader, db: DB):
    return [model_out(m) for m in db.scalars(select(RankingModel).where(
        RankingModel.project_id == ctx.project.id).order_by(RankingModel.created_at.desc()))]


class RankIn(BaseModel):
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    model_id: uuid.UUID | None = Field(default=None, description="Omit for the M13 baseline")
    mcda_result_id: uuid.UUID | None = None
    exclusions: dict[str, Any] = Field(default_factory=dict)


@router.post("/ranking")
def rank_sites(body: RankIn, request: Request, ctx: Siter, db: DB, settings: Config):
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    model = None
    if body.model_id:
        model = db.get(RankingModel, body.model_id)
        if model is None or model.project_id != ctx.project.id:
            raise NotFoundError("Model not found")
    mcda = rk.latest_mcda(db, ctx.project.id, body.mcda_result_id) if model is None else None
    res = rk.rank(db, ObjectStore(settings.storage_dir), cands, model=model, mcda=mcda,
                  exclusion_cfg=body.exclusions)
    basis = (f"trained {model.algorithm} model {model.id} ({model.labels_used} verified labels)"
             if model else f"M13 MCDA baseline (result {mcda.id}); no trained model used")
    result = {"basis": basis, **res,
              "note": "Screening ranks to plan field work; not approval of any site or design.",
              "warnings": [model_out(model)["warning"]] if model and
              model.trained_on_demo_data else []}
    params = body.model_dump(mode="json")
    row = AnalysisResult(project_id=ctx.project.id, kind="site_ranking", params=params,
                         params_hash=params_hash("ranking", params, []),
                         inputs=[{"candidate_id": str(c.id)} for c in cands], result=result,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "ranking.run", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details={"basis": basis})
    db.commit()
    return {"id": str(row.id), **result}


class AgentCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/agents/site-selection")
def describe_agent(ctx: Reader):
    return site_selection.agent.describe()


@router.post("/agents/site-selection")
def call_agent(body: AgentCall, ctx: Reader, db: DB, settings: Config):
    return site_selection.agent.call(
        AgentContext(db, ctx.project.id, ctx.auth.user.id, settings), body.tool, body.arguments)
