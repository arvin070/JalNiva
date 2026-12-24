"""M32 preliminary DPR APIs: compile, version, review, export."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, Config, ProjectContext, project_role, require_project
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.dpr import compile as dc
from app.dpr import export as dx
from app.models.project import Project
from app.models.reports import DprReport, DprVersion
from app.services import audit
from app.services.ingest import store_for

EXPORT_VERSION = "1"  # bump when the DOCX/PDF layout changes, to invalidate cached exports
router = APIRouter(prefix="/projects/{project_id}/dpr", tags=["detailed project reports"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Drafter = Annotated[ProjectContext, Depends(require_project(Permission.REPORT_DRAFT))]
Approver = Annotated[ProjectContext, Depends(require_project(Permission.REPORT_APPROVE))]


class Sourced(BaseModel):
    source: str = Field(min_length=3, max_length=300)


class Objectives(Sourced):
    items: list[str] = Field(min_length=1, max_length=20)


class Beneficiaries(Sourced):
    text: str = Field(min_length=3, max_length=1000)


class Inputs(BaseModel):
    objectives: Objectives | None = None
    beneficiaries: Beneficiaries | None = None


class ReportIn(BaseModel):
    scope: Literal["site", "village", "district"]
    candidate_site_id: uuid.UUID | None = None
    village: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=300)
    inputs: Inputs = Field(default_factory=Inputs)


def _sha(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()
                          ).hexdigest()


def _readable(db, ctx) -> list[Project]:
    projs = db.scalars(select(Project).where(
        Project.organization_id == ctx.project.organization_id))
    return [p for p in projs if project_role(db, ctx.auth, p) is not None]


def _compile(db, settings, ctx, rep: DprReport) -> DprVersion:
    try:
        cands, label, projs = dc.scope_candidates(db, ctx.project, rep.scope,
                                                  rep.candidate_site_id, rep.village,
                                                  _readable(db, ctx))
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    content = dc.compile_report(db, store_for(settings), ctx.project, ctx.role, rep.scope,
                                cands, rep.inputs or {}, rep.title or label, projs)
    for v in db.scalars(select(DprVersion).where(DprVersion.report_id == rep.id,
                                                 DprVersion.status.in_(("draft", "returned",
                                                                        "in_review")))):
        v.status = "superseded"
        v.history = [*v.history, {"at": datetime.now(UTC).isoformat(), "action":
                                  "superseded", "by": str(ctx.auth.user.id)}]
    rep.current_version += 1
    rep.updated_at = datetime.now(UTC)
    v = DprVersion(report_id=rep.id, version=rep.current_version, content=content,
                   content_sha256=_sha(content), status="draft",
                   compiled_by_id=ctx.auth.user.id,
                   history=[{"at": datetime.now(UTC).isoformat(), "action": "compiled",
                             "by": str(ctx.auth.user.id)}])
    db.add(v)
    db.flush()
    return v


def _vmeta(v: DprVersion) -> dict:
    return {"version": v.version, "status": v.status, "content_sha256": v.content_sha256,
            "compiled_at": v.compiled_at.isoformat(),
            "compiled_by_id": str(v.compiled_by_id) if v.compiled_by_id else None,
            "reviewed_by_id": str(v.reviewed_by_id) if v.reviewed_by_id else None,
            "reviewed_at": v.reviewed_at.isoformat() if v.reviewed_at else None,
            "reviewer_designation": v.reviewer_designation, "review_notes": v.review_notes,
            "gap_count": v.content.get("gap_count"),
            "uses_demonstration_data": v.content.get("uses_demonstration_data"),
            "status_line": dx.status_line({"status": v.status, "version": v.version,
                                           "reviewer_designation": v.reviewer_designation,
                                           "reviewed_at": v.reviewed_at.isoformat()
                                           if v.reviewed_at else None}),
            "history": v.history}


def _report(db, ctx, rid) -> DprReport:
    r = db.get(DprReport, rid)
    if r is None or r.project_id != ctx.project.id:
        raise NotFoundError("Report not found")
    return r


def _version(db, rep, v: int | None) -> DprVersion:
    x = db.scalar(select(DprVersion).where(DprVersion.report_id == rep.id,
                                           DprVersion.version == (v or rep.current_version)))
    if x is None:
        raise NotFoundError("Version not found")
    return x


def _view(db, rep, v: DprVersion, content: bool = True) -> dict[str, Any]:
    versions = list(db.scalars(select(DprVersion).where(DprVersion.report_id == rep.id)
                               .order_by(DprVersion.version)))
    out = {"id": str(rep.id), "scope": rep.scope, "title": rep.title or v.content["title"],
           "candidate_site_id": str(rep.candidate_site_id) if rep.candidate_site_id else None,
           "village": rep.village, "inputs": rep.inputs, "current_version": rep.current_version,
           "version": _vmeta(v), "versions": [_vmeta(x) | {"history": None} for x in versions]}
    if content:
        out["content"] = v.content
    return out


def _log(db, ctx, request, action, rid, **details):
    audit.record(db, f"dpr.{action}", actor=ctx.auth.user, request=request,
                 entity_type="dpr_report", entity_id=rid, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details=details)


@router.post("", status_code=status.HTTP_201_CREATED)
def create(body: ReportIn, request: Request, ctx: Drafter, db: DB, settings: Config):
    rep = DprReport(project_id=ctx.project.id, scope=body.scope,
                    candidate_site_id=body.candidate_site_id, village=body.village,
                    title=body.title, inputs=body.inputs.model_dump(exclude_none=True),
                    current_version=0, created_by_id=ctx.auth.user.id)
    db.add(rep)
    db.flush()
    v = _compile(db, settings, ctx, rep)
    _log(db, ctx, request, "compile", rep.id, version=v.version, sha=v.content_sha256)
    db.commit()
    return _view(db, rep, v)


@router.get("")
def list_reports(ctx: Reader, db: DB):
    out = []
    for r in db.scalars(select(DprReport).where(DprReport.project_id == ctx.project.id)
                        .order_by(DprReport.created_at)):
        out.append(_view(db, r, _version(db, r, None), content=False))
    return out


@router.get("/{report_id}")
def get_report(report_id: uuid.UUID, ctx: Reader, db: DB, version: int | None = None):
    rep = _report(db, ctx, report_id)
    return _view(db, rep, _version(db, rep, version))


@router.put("/{report_id}/inputs")
def set_inputs(report_id: uuid.UUID, body: Inputs, request: Request, ctx: Drafter, db: DB):
    rep = _report(db, ctx, report_id)
    rep.inputs = {**rep.inputs, **body.model_dump(exclude_none=True)}
    _log(db, ctx, request, "inputs", rep.id)
    db.commit()
    return {"inputs": rep.inputs, "note": "Recompile to include the new inputs."}


@router.post("/{report_id}/compile")
def recompile(report_id: uuid.UUID, request: Request, ctx: Drafter, db: DB, settings: Config):
    """New version from the current records. Earlier unapproved versions are superseded;
    an approved version stays approved and remains exportable."""
    rep = _report(db, ctx, report_id)
    v = _compile(db, settings, ctx, rep)
    _log(db, ctx, request, "compile", rep.id, version=v.version, sha=v.content_sha256)
    db.commit()
    return _view(db, rep, v)


@router.post("/{report_id}/versions/{version}/submit")
def submit(report_id: uuid.UUID, version: int, request: Request, ctx: Drafter, db: DB):
    rep = _report(db, ctx, report_id)
    v = _version(db, rep, version)
    if v.status not in ("draft", "returned"):
        raise ConflictError(f"Version {version} is '{v.status}'")
    v.status, v.submitted_by_id = "in_review", ctx.auth.user.id
    v.history = [*v.history, {"at": datetime.now(UTC).isoformat(), "action": "submitted",
                              "by": str(ctx.auth.user.id)}]
    _log(db, ctx, request, "submit", rep.id, version=version)
    db.commit()
    return _view(db, rep, v, content=False)


class ReviewIn(BaseModel):
    decision: Literal["approve", "return"]
    reviewer_designation: str = Field(min_length=3, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)


@router.post("/{report_id}/versions/{version}/review")
def review(report_id: uuid.UUID, version: int, body: ReviewIn, request: Request,
           ctx: Approver, db: DB):
    rep = _report(db, ctx, report_id)
    v = _version(db, rep, version)
    if v.status != "in_review":
        raise ConflictError(f"Version {version} is '{v.status}', not in review")
    if ctx.auth.user.id in (v.compiled_by_id, v.submitted_by_id):
        raise ForbiddenError("A report is reviewed by someone other than its compiler and "
                             "submitter")
    if body.decision == "return" and not body.notes:
        raise ValidationAppError("Say what needs to change")
    if body.decision == "approve" and v.content.get("uses_demonstration_data") and not (
            body.notes and "demonstration" in body.notes.lower()):
        raise ValidationAppError("This version uses demonstration data; approving it needs a "
                                 "note acknowledging that")
    now = datetime.now(UTC)
    v.status = "approved" if body.decision == "approve" else "returned"
    v.reviewed_by_id, v.reviewed_at = ctx.auth.user.id, now
    v.reviewer_designation, v.review_notes = body.reviewer_designation, body.notes
    if v.status == "approved":
        for old in db.scalars(select(DprVersion).where(DprVersion.report_id == rep.id,
                                                       DprVersion.status == "approved",
                                                       DprVersion.id != v.id)):
            old.status = "superseded"
    v.history = [*v.history, {"at": now.isoformat(), "action": v.status,
                              "by": str(ctx.auth.user.id), "notes": body.notes}]
    _log(db, ctx, request, "review", rep.id, version=version, decision=body.decision)
    db.commit()
    return _view(db, rep, v, content=False)


@router.get("/{report_id}/export.{fmt}")
def export(report_id: uuid.UUID, fmt: Literal["docx", "pdf"], request: Request, ctx: Reader,
           db: DB, settings: Config, version: int | None = None):
    rep = _report(db, ctx, report_id)
    v = _version(db, rep, version)
    if _sha(v.content) != v.content_sha256:
        raise ConflictError("Stored report content no longer matches its checksum")
    meta = _vmeta(v)
    store = store_for(settings)
    # Rendering a PDF takes ~0.7 s; cache by content checksum + review state + format.
    key = hashlib.sha256(f"{v.content_sha256}|{v.status}|{meta['reviewed_at']}|"
                         f"{meta['reviewer_designation']}|{fmt}|{EXPORT_VERSION}"
                         .encode()).hexdigest()
    cached = store.cache_dir / "dpr" / f"{key}.{fmt}"
    if cached.exists():
        data = cached.read_bytes()
    else:
        data = dx.to_docx(v.content, meta, store) if fmt == "docx" else \
            dx.to_pdf(v.content, meta, store)
        cached.parent.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(cached)
    tag = "approved" if v.status == "approved" else "PRELIMINARY-DRAFT"
    name = f"DPR_{ctx.project.code}_{rep.scope}_v{v.version}_{tag}.{fmt}"
    _log(db, ctx, request, "export", rep.id, version=v.version, format=fmt)
    db.commit()
    media = "application/pdf" if fmt == "pdf" else (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    return Response(data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "X-Report-Status": v.status,
                             "X-Content-SHA256": v.content_sha256})
