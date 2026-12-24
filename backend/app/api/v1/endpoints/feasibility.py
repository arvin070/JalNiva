"""M19 feasibility decision APIs: evaluate, compare sites, nearby alternatives."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from geoalchemy2 import Geography
from pydantic import BaseModel, Field
from sqlalchemy import cast, func, select

from app.api.deps import DB, ProjectContext, require_project
from app.api.v1.endpoints.recommendations import load_candidates
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.feasibility import engine as fe
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.processing.jobs import params_hash, software_versions
from app.services import audit, rulesets
from app.services.site_params import latest_result

rulesets.register_validator("feasibility_decision", fe.validate_rules)

router = APIRouter(prefix="/projects/{project_id}/feasibility", tags=["feasibility decision"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]
RANK = {s: i for i, s in enumerate(("recommended_for_field_verification",
                                    "conditionally_suitable", "further_investigation_required",
                                    "insufficient_data", "excluded_by_verified_constraint"))}


class EvaluateIn(BaseModel):
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    rule_version: str | None = None
    alternatives_radius_m: float | None = Field(default=None, gt=0, le=20000)


def _alternatives(db, c: CandidateSite, decisions: dict, radius: float, limit: int):
    """Other evaluated candidates nearby with an equal or better status."""
    geog = cast(CandidateSite.geom, Geography(srid=4326))
    me = select(cast(CandidateSite.geom, Geography(srid=4326))).where(
        CandidateSite.id == c.id).scalar_subquery()
    dist = func.ST_Distance(geog, me)
    rows = db.execute(select(CandidateSite.id, dist).where(
        CandidateSite.project_id == c.project_id, CandidateSite.id != c.id,
        CandidateSite.id.in_([uuid.UUID(k) for k in decisions]),
        func.ST_DWithin(geog, me, radius)).order_by(dist)).all()
    mine = RANK[decisions[str(c.id)]["status"]]
    out = []
    for cid, d in rows:
        other = decisions[str(cid)]
        if RANK[other["status"]] <= mine:
            out.append({"candidate_id": str(cid), "candidate_code": other["candidate_code"],
                        "structure_type": other["structure_type"], "status": other["status"],
                        "score": other["score"], "distance_m": round(float(d), 1)})
    return out[:limit]


@router.post("/evaluate")
def evaluate(body: EvaluateIn, request: Request, ctx: Siter, db: DB):
    rules, meta = rulesets.resolve(db, "feasibility_decision", body.rule_version)
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    decisions = {str(c.id): fe.evaluate(db, c, rules) for c in cands}
    radius = body.alternatives_radius_m or rules.get("alternatives_radius_m", 1000)
    for c in cands:
        decisions[str(c.id)]["alternative_nearby_candidates"] = _alternatives(
            db, c, decisions, radius, rules.get("alternatives_max", 5))
    counts = {s: sum(1 for d in decisions.values() if d["status"] == s) for s in fe.STATUSES}
    result = {"rule_set": meta, "candidates": decisions, "status_counts": counts,
              "notice": fe.NOTICE,
              "warnings": [] if meta["status"] == "approved" else [
                  f"Decision rules {meta['version']} are '{meta['status']}' (not reviewed)"]}
    params = body.model_dump(mode="json")
    row = AnalysisResult(project_id=ctx.project.id, kind="feasibility_decision", params=params,
                         params_hash=params_hash("feasibility", params, []),
                         inputs=[{"candidate_id": str(c.id)} for c in cands], result=result,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "feasibility.evaluate", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details=counts)
    db.commit()
    return {"id": str(row.id), **result}


def _result(db, ctx, rid) -> AnalysisResult:
    q = select(AnalysisResult).where(AnalysisResult.project_id == ctx.project.id,
                                     AnalysisResult.kind == "feasibility_decision")
    if rid:
        q = q.where(AnalysisResult.id == rid)
    r = db.scalar(q.order_by(AnalysisResult.created_at.desc()))
    if r is None:
        raise NotFoundError("No feasibility evaluation found; run /feasibility/evaluate")
    return r


@router.get("/{result_id}")
def get_result(result_id: uuid.UUID, ctx: Reader, db: DB):
    r = _result(db, ctx, result_id)
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), **r.result}


class CompareIn(BaseModel):
    candidate_ids: list[uuid.UUID] = Field(min_length=2, max_length=10)
    result_id: uuid.UUID | None = None


def _row(db, cid: str, d: dict) -> dict[str, Any]:
    c = db.get(CandidateSite, uuid.UUID(cid))
    hz = latest_result(db, c.project_id, "hazard_screening", c.id) or {}
    env = latest_result(db, c.project_id, "environmental_screening", c.id) or {}
    land = latest_result(db, c.project_id, "land_analysis", c.id) or {}
    rec = latest_result(db, c.project_id, "structure_recommendation", c.id) or {}
    m12 = next((a["status"] for a in rec.get("alternatives", [])
                if a["structure"] == c.structure_type), None)
    return {"candidate_id": cid, "candidate_code": d["candidate_code"],
            "structure_type": d["structure_type"], "status": d["status"], "score": d["score"],
            "engineering_rules": m12,
            "hazards": {k: v["category"] for k, v in (hz.get("hazards") or {}).items()},
            "environmental_risk": env.get("risk_score"), "land_status": land.get("land_status"),
            "land_feasibility": land.get("land_feasibility"),
            "unresolved_critical": sum(1 for i in d["unresolved_issues"]
                                       if i["severity"] == "critical"),
            "unresolved_total": len(d["unresolved_issues"]),
            "elevation_m": c.elevation_m}


@router.post("/compare")
def compare(body: CompareIn, ctx: Reader, db: DB):
    """Side-by-side comparison from a stored evaluation (default: the latest)."""
    r = _result(db, ctx, body.result_id)
    missing = [str(i) for i in body.candidate_ids if str(i) not in r.result["candidates"]]
    if missing:
        raise ValidationAppError("Candidates not in this evaluation", details={"missing": missing})
    rows = [_row(db, str(i), r.result["candidates"][str(i)]) for i in body.candidate_ids]
    rows.sort(key=lambda x: (RANK[x["status"]], -(x["score"] or -1), x["candidate_code"] or ""))
    for n, x in enumerate(rows, start=1):
        x["order"] = n
    fields = [k for k in rows[0] if k not in ("candidate_id", "candidate_code", "order")]
    differs = [k for k in fields if len({str(x[k]) for x in rows}) > 1]
    return {"result_id": str(r.id), "rows": rows, "fields_that_differ": differs,
            "ordering": "status first, then score — score never outranks a worse status",
            "notice": fe.NOTICE}
