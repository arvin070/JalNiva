"""M18 permission and compliance APIs and the Land and Legal Agent."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.agents import land_legal
from app.agents.base import AgentContext
from app.api.deps import DB, Auth, Config, ProjectContext, require_project
from app.api.v1.endpoints.recommendations import load_candidates
from app.compliance import engine as ce
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.models.compliance import (
    VERIFICATION_STATUSES,
    ComplianceDocument,
    ComplianceVerification,
)
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.processing.jobs import params_hash, software_versions
from app.services import audit, rulesets

rulesets.register_validator("permission_registry", ce.validate_registry)

router = APIRouter(tags=["permissions and compliance"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]
Verifier = Annotated[ProjectContext, Depends(require_project(Permission.COMPLIANCE_VERIFY))]


@router.get("/permissions/registry")
def registry(auth: Auth, db: DB, version: str | None = None):
    content, meta = rulesets.resolve(db, "permission_registry", version)
    return {"meta": meta, "registry": content, "notice": ce.NOTICE}


def _records(db, project_id, candidate_id, version):
    """Records for this candidate plus project-wide ones (candidate not set)."""
    def q(model):
        return db.scalars(select(model).where(
            model.project_id == project_id, model.registry_version == version,
            or_(model.candidate_site_id == candidate_id, model.candidate_site_id.is_(None))))
    docs = [{"id": str(d.id), "rule_id": d.rule_id, "document_id": d.document_id,
             "title": d.title, "reference": d.reference,
             "scope": "candidate" if d.candidate_site_id else "project",
             "submitted_at": d.submitted_at.isoformat()} for d in q(ComplianceDocument)]
    vers = [{"id": str(v.id), "rule_id": v.rule_id, "status": v.status,
             "officer_designation": v.officer_designation,
             "evidence_reference": v.evidence_reference, "notes": v.notes,
             "verified_by_id": str(v.verified_by_id), "verified_at": v.verified_at.isoformat(),
             "scope": "candidate" if v.candidate_site_id else "project"}
            for v in q(ComplianceVerification)]
    return docs, vers


class ChecklistIn(BaseModel):
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    registry_version: str | None = None
    project_facts: dict[str, Any] = Field(
        default_factory=dict, description="e.g. {'funding_scheme': 'MGNREGS', "
                                          "'executing_agency': 'panchayat', '_source': '...'}")


def build(db, project_id, cands, version_req, project_facts):
    reg, meta = rulesets.resolve(db, "permission_registry", version_req)
    unknown = sorted(set(project_facts) - set(reg["facts"]) - {"_source"})
    if unknown:
        raise ValidationAppError(f"Unknown facts {unknown}", details={"facts": list(reg["facts"])})
    if project_facts and not project_facts.get("_source"):
        raise ValidationAppError("project_facts need a '_source'")
    out = {}
    for c in cands:
        facts, src = ce.site_facts(db, c, project_facts)
        docs, vers = _records(db, project_id, c.id, meta["version"])
        out[str(c.id)] = {"candidate_code": c.candidate_code, "structure_type": c.structure_type,
                          **ce.checklist(reg, facts, src, docs, vers)}
    return out, meta


@router.post("/projects/{project_id}/permissions/checklist")
def make_checklist(body: ChecklistIn, request: Request, ctx: Siter, db: DB):
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    out, meta = build(db, ctx.project.id, cands, body.registry_version, body.project_facts)
    by_dept: dict[str, int] = {}
    for c in out.values():
        for i in c["items"]:
            by_dept[i["department"]] = by_dept.get(i["department"], 0) + 1
    result = {"registry": meta, "candidates": out, "items_by_department": by_dept,
              "notice": ce.NOTICE,
              "warnings": [] if meta["status"] == "approved" else [
                  f"Registry {meta['version']} is '{meta['status']}'; its rules are unverified "
                  "templates until an authorised reviewer approves a version"]}
    params = body.model_dump(mode="json")
    row = AnalysisResult(project_id=ctx.project.id, kind="permission_checklist", params=params,
                         params_hash=params_hash("permits", params, []),
                         inputs=[{"candidate_id": str(c.id)} for c in cands], result=result,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "permissions.checklist", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"registry": meta["version"], "candidates": len(cands)})
    db.commit()
    return {"id": str(row.id), **result}


@router.get("/projects/{project_id}/permissions/missing-documents")
def missing_documents(ctx: Reader, db: DB, candidate_id: uuid.UUID,
                      registry_version: str | None = None):
    """Live report from the current registry, facts and registered documents."""
    c = db.get(CandidateSite, candidate_id)
    if c is None or c.project_id != ctx.project.id:
        raise NotFoundError("Candidate not found")
    prev = db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id == ctx.project.id,
        AnalysisResult.kind == "permission_checklist").order_by(
        AnalysisResult.created_at.desc()))
    pf = (prev.params.get("project_facts") if prev else None) or {}
    out, meta = build(db, ctx.project.id, [c], registry_version, pf)
    item = out[str(c.id)]
    return {"candidate_code": c.candidate_code, "registry": meta,
            "missing_documents": item["missing_documents"],
            "undetermined_requirements": item["undetermined"], "notice": ce.NOTICE}


def _rule(db, version, rule_id, document_id=None) -> tuple[dict, dict]:
    reg, meta = rulesets.resolve(db, "permission_registry", version)
    rule = next((r for r in reg["rules"] if r["id"] == rule_id), None)
    if rule is None:
        raise ValidationAppError(f"Rule {rule_id} is not in registry {meta['version']}")
    if document_id and document_id not in {d["id"] for d in rule["required_documents"]}:
        raise ValidationAppError(f"Document '{document_id}' is not required by {rule_id}")
    return rule, meta


def _cand(db, ctx, cid):
    if cid is None:
        return None
    c = db.get(CandidateSite, cid)
    if c is None or c.project_id != ctx.project.id:
        raise NotFoundError("Candidate not found")
    return c.id


class DocumentIn(BaseModel):
    candidate_site_id: uuid.UUID | None = Field(default=None, description="omit: project-wide")
    registry_version: str | None = None
    rule_id: str
    document_id: str
    title: str = Field(min_length=3, max_length=300)
    reference: str = Field(min_length=3, max_length=300,
                           description="file number, letter reference, or stored dataset id")
    notes: str | None = None


@router.post("/projects/{project_id}/permissions/documents",
             status_code=status.HTTP_201_CREATED)
def register_document(body: DocumentIn, request: Request, ctx: Siter, db: DB):
    _, meta = _rule(db, body.registry_version, body.rule_id, body.document_id)
    d = ComplianceDocument(project_id=ctx.project.id,
                           candidate_site_id=_cand(db, ctx, body.candidate_site_id),
                           registry_version=meta["version"], rule_id=body.rule_id,
                           document_id=body.document_id, title=body.title,
                           reference=body.reference, notes=body.notes,
                           submitted_by_id=ctx.auth.user.id)
    db.add(d)
    db.flush()
    audit.record(db, "permissions.document", actor=ctx.auth.user, request=request,
                 entity_type="compliance_document", entity_id=d.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"rule": body.rule_id, "document": body.document_id})
    db.commit()
    return {"id": str(d.id), "registry_version": d.registry_version,
            "note": "Registering a document does not mean the requirement is met."}


class VerificationIn(BaseModel):
    candidate_site_id: uuid.UUID | None = None
    registry_version: str | None = None
    rule_id: str
    status: str
    officer_designation: str = Field(min_length=3, max_length=200)
    evidence_reference: str = Field(min_length=5, max_length=300,
                                    description="Order / letter number and date")
    notes: str | None = None


@router.post("/projects/{project_id}/permissions/verifications",
             status_code=status.HTTP_201_CREATED)
def verify(body: VerificationIn, request: Request, ctx: Verifier, db: DB):
    """Record an authorised officer's verification. This is the only way a requirement
    becomes 'obtained' or 'not required'."""
    if body.status not in VERIFICATION_STATUSES:
        raise ValidationAppError(f"status must be one of {VERIFICATION_STATUSES}")
    _, meta = _rule(db, body.registry_version, body.rule_id)
    v = ComplianceVerification(project_id=ctx.project.id,
                               candidate_site_id=_cand(db, ctx, body.candidate_site_id),
                               registry_version=meta["version"], rule_id=body.rule_id,
                               status=body.status, officer_designation=body.officer_designation,
                               evidence_reference=body.evidence_reference, notes=body.notes,
                               verified_by_id=ctx.auth.user.id)
    db.add(v)
    db.flush()
    audit.record(db, "permissions.verify", actor=ctx.auth.user, request=request,
                 entity_type="compliance_verification", entity_id=v.id,
                 project_id=ctx.project.id, organization_id=ctx.project.organization_id,
                 details={"rule": body.rule_id, "status": body.status,
                          "evidence": body.evidence_reference})
    db.commit()
    return {"id": str(v.id), "status": v.status, "registry_version": v.registry_version}


@router.get("/projects/{project_id}/permissions/records")
def records(ctx: Reader, db: DB, candidate_id: uuid.UUID | None = None,
            registry_version: str | None = None):
    _, meta = rulesets.resolve(db, "permission_registry", registry_version)
    docs, vers = _records(db, ctx.project.id, candidate_id, meta["version"])
    return {"documents": docs, "verifications": vers, "registry_version": meta["version"]}


class AgentCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/projects/{project_id}/agents/land-legal")
def describe_agent(ctx: Reader):
    return land_legal.agent.describe()


@router.post("/projects/{project_id}/agents/land-legal")
def call_agent(body: AgentCall, ctx: Reader, db: DB, settings: Config):
    return land_legal.agent.call(AgentContext(db, ctx.project.id, ctx.auth.user.id, settings),
                                 body.tool, body.arguments)
