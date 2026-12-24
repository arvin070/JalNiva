"""M12 APIs: rule-set versions (author → review → approve) and structure recommendations."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, Auth, AuthContext, Config, ProjectContext, require_project
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission, has_permission
from app.models.base import utcnow
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.models.rules import RuleSet
from app.processing.jobs import params_hash, software_versions
from app.rules import engine
from app.services import audit, rulesets
from app.services.site_params import candidate_params

router = APIRouter(tags=["rules and recommendations"])
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]


def _need(auth: AuthContext, perm: Permission) -> None:
    """Rule sets are platform-wide: the permission is needed in at least one organization."""
    if auth.user.is_platform_admin or any(has_permission(r, perm)
                                          for r in auth.org_roles.values()):
        return
    raise ForbiddenError(f"Your roles do not include '{perm.value}'")


def rs_out(r: RuleSet, content: bool = False) -> dict:
    out = {"id": str(r.id), "kind": r.kind, "version": r.version, "status": r.status,
           "checksum_sha256": r.checksum_sha256, "based_on_version": r.based_on_version,
           "change_notes": r.change_notes, "file_uri": r.file_uri,
           "created_by_id": str(r.created_by_id) if r.created_by_id else None,
           "created_at": r.created_at.isoformat(),
           "reviewed_by_id": str(r.reviewed_by_id) if r.reviewed_by_id else None,
           "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
           "review_notes": r.review_notes}
    if content:
        out["content"] = r.content
    return out


@router.get("/rule-sets")
def list_rule_sets(auth: Auth, db: DB, kind: str = "structure_recommendation"):
    builtin = [{"kind": kind, "version": v, "status": c.get("status"), "source": "builtin_file",
                "checksum_sha256": engine.checksum(c)}
               for v, c in engine.builtin_versions(kind).items()]
    rows = db.scalars(select(RuleSet).where(RuleSet.kind == kind)
                      .order_by(RuleSet.created_at.desc()))
    _, active = rulesets.resolve(db, kind, None)
    return {"active_default": active, "builtin": builtin,
            "engineer_versions": [rs_out(r) for r in rows]}


@router.get("/rule-sets/{kind}/{version}")
def get_rule_set(kind: str, version: str, auth: Auth, db: DB):
    content, meta = rulesets.resolve(db, kind, version)
    return {"meta": meta, "content": content}


class RuleSetIn(BaseModel):
    kind: str = "structure_recommendation"
    version: str = Field(pattern=r"^[0-9A-Za-z._-]{1,40}$")
    content: dict[str, Any]
    based_on_version: str | None = None
    change_notes: str | None = Field(default=None, max_length=5000)


@router.post("/rule-sets", status_code=status.HTTP_201_CREATED)
def create_rule_set(body: RuleSetIn, request: Request, auth: Auth, db: DB):
    _need(auth, Permission.RULES_EDIT)
    content = {**body.content, "kind": body.kind, "version": body.version}
    rulesets.validate(body.kind, content)
    if body.version in engine.builtin_versions(body.kind) or db.scalar(
            select(RuleSet.id).where(RuleSet.kind == body.kind, RuleSet.version == body.version)):
        raise ConflictError(f"Version {body.version} already exists")
    r = RuleSet(kind=body.kind, version=body.version, content=content,
                checksum_sha256=engine.checksum(content), based_on_version=body.based_on_version,
                change_notes=body.change_notes, created_by_id=auth.user.id)
    db.add(r)
    db.flush()
    audit.record(db, "rules.create", actor=auth.user, request=request, entity_type="rule_set",
                 entity_id=r.id, details={"kind": r.kind, "version": r.version})
    db.commit()
    return rs_out(r, content=True)


def _row(db, rid) -> RuleSet:
    r = db.get(RuleSet, rid)
    if r is None:
        raise NotFoundError("Rule set not found")
    return r


class RuleSetUpdate(BaseModel):
    content: dict[str, Any]
    change_notes: str | None = None


@router.put("/rule-sets/{rule_set_id}")
def update_rule_set(rule_set_id: uuid.UUID, body: RuleSetUpdate, request: Request, auth: Auth,
                    db: DB):
    _need(auth, Permission.RULES_EDIT)
    r = _row(db, rule_set_id)
    if r.status != "draft":
        raise ConflictError("Only drafts can be edited; create a new version instead")
    if r.created_by_id != auth.user.id:
        raise ForbiddenError("Only the author can edit a draft")
    content = {**body.content, "kind": r.kind, "version": r.version}
    rulesets.validate(r.kind, content)
    r.content, r.checksum_sha256 = content, engine.checksum(content)
    if body.change_notes is not None:
        r.change_notes = body.change_notes
    audit.record(db, "rules.update", actor=auth.user, request=request, entity_type="rule_set",
                 entity_id=r.id)
    db.commit()
    return rs_out(r, content=True)


@router.post("/rule-sets/{rule_set_id}/submit")
def submit_rule_set(rule_set_id: uuid.UUID, request: Request, auth: Auth, db: DB):
    _need(auth, Permission.RULES_EDIT)
    r = _row(db, rule_set_id)
    if r.status != "draft" or r.created_by_id != auth.user.id:
        raise ConflictError("Only the author can submit a draft")
    r.status, r.submitted_at = "in_review", utcnow()
    audit.record(db, "rules.submit", actor=auth.user, request=request, entity_type="rule_set",
                 entity_id=r.id)
    db.commit()
    return rs_out(r)


class ReviewIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    notes: str = Field(min_length=3, max_length=5000)


@router.post("/rule-sets/{rule_set_id}/review")
def review_rule_set(rule_set_id: uuid.UUID, body: ReviewIn, request: Request, auth: Auth,
                    db: DB, settings: Config):
    """A second qualified person approves or rejects. Approval exports the version as a
    configuration file; it approves screening rules, not any design."""
    _need(auth, Permission.RULES_REVIEW)
    r = _row(db, rule_set_id)
    if r.status != "in_review":
        raise ConflictError(f"Rule set is {r.status}, not in review")
    if r.created_by_id == auth.user.id:
        raise ForbiddenError("The author cannot review their own rule set")
    r.reviewed_by_id, r.reviewed_at, r.review_notes = auth.user.id, utcnow(), body.notes
    if body.decision == "approve":
        r.status = "approved"
        r.file_uri = rulesets.export_file(settings.storage_dir, r)
    else:
        r.status = "draft"
    audit.record(db, f"rules.{body.decision}", actor=auth.user, request=request,
                 entity_type="rule_set", entity_id=r.id,
                 details={"version": r.version, "checksum": r.checksum_sha256})
    db.commit()
    return rs_out(r)


@router.post("/rule-sets/{rule_set_id}/retire")
def retire_rule_set(rule_set_id: uuid.UUID, request: Request, auth: Auth, db: DB):
    _need(auth, Permission.RULES_REVIEW)
    r = _row(db, rule_set_id)
    if r.status != "approved":
        raise ConflictError("Only approved rule sets can be retired")
    r.status = "retired"
    audit.record(db, "rules.retire", actor=auth.user, request=request, entity_type="rule_set",
                 entity_id=r.id)
    db.commit()
    return rs_out(r)


# ---- recommendations ---------------------------------------------------------------------


class RecommendIn(BaseModel):
    candidate_ids: list[uuid.UUID] | None = Field(default=None, max_length=2000)
    candidate_job_id: uuid.UUID | None = None
    rule_version: str | None = None
    objectives: dict[str, float] = Field(default_factory=lambda: {"recharge": 1.0,
                                                                   "storage": 1.0})
    site_parameters: dict[str, dict[str, Any]] = Field(default_factory=dict)


def load_candidates(db, project_id, ids, job_id) -> list[CandidateSite]:
    if not ids and not job_id:
        raise ValidationAppError("Give candidate_ids or candidate_job_id")
    q = select(CandidateSite).where(CandidateSite.project_id == project_id)
    q = q.where(CandidateSite.id.in_(ids)) if ids else q.where(CandidateSite.job_id == job_id)
    rows = db.scalars(q.order_by(CandidateSite.candidate_code)).all()
    if ids and len(rows) != len(set(ids)):
        raise NotFoundError("Some candidates were not found in this project")
    if not rows:
        raise NotFoundError("No candidates found")
    return rows


@router.post("/projects/{project_id}/recommendations")
def recommend(body: RecommendIn, request: Request, ctx: Siter, db: DB):
    rules, meta = rulesets.resolve(db, "structure_recommendation", body.rule_version)
    unknown_obj = sorted(set(body.objectives) - set(rules.get("objectives", [])))
    if unknown_obj:
        raise ValidationAppError(f"Unknown objectives {unknown_obj}",
                                 details={"objectives": rules.get("objectives")})
    rows = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    out = {}
    for c in rows:
        params, sources = candidate_params(db, c, body.site_parameters.get(str(c.id)))
        ev = engine.evaluate(rules, params, body.objectives)
        out[str(c.id)] = {"candidate_code": c.candidate_code, "generated_as": c.structure_type,
                          "parameters": params, "parameter_sources": sources, **ev}
    warnings = []
    if meta["status"] != "approved":
        warnings.append(f"Rule set {meta['version']} is '{meta['status']}', not engineer-approved")
    result = {"banner": engine.BANNER, "rule_set": meta, "objectives": body.objectives,
              "candidates": out, "warnings": warnings,
              "summary": {s: sum(1 for v in out.values() if s in v["suitable_alternatives"])
                          for s in rules["structures"]}}
    params = body.model_dump(mode="json")
    row = AnalysisResult(project_id=ctx.project.id, kind="structure_recommendation",
                         params=params, params_hash=params_hash("rec", params, []),
                         inputs=[{"candidate_id": k} for k in out], result=result,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "recommendation.run", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"rule_version": meta["version"], "candidates": len(out)})
    db.commit()
    return {"id": str(row.id), **result}


@router.get("/projects/{project_id}/recommendations/{result_id}")
def get_recommendation(result_id: uuid.UUID, ctx: Reader, db: DB):
    r = db.get(AnalysisResult, result_id)
    if r is None or r.project_id != ctx.project.id or r.kind != "structure_recommendation":
        raise NotFoundError("Recommendation not found")
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), **r.result}
