"""M35 field verification APIs used by the offline PWA and the officers' dashboard."""

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from fastapi.responses import FileResponse
from geoalchemy2.shape import to_shape
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission, has_permission
from app.field import service as svc
from app.models.field import FieldAssignment, FieldPhoto, FieldSubmission, SiteDecision
from app.models.geo import CandidateSite
from app.services import audit
from app.services.ingest import store_for

router = APIRouter(prefix="/projects/{project_id}/field", tags=["field verification"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Submitter = Annotated[ProjectContext, Depends(require_project(Permission.SURVEY_SUBMIT))]
Assigner = Annotated[ProjectContext, Depends(require_project(Permission.FIELD_ASSIGN))]
Decider = Annotated[ProjectContext, Depends(require_project(Permission.FIELD_DECIDE))]


def _log(db, ctx, request, action, entity_id, **details):
    audit.record(db, f"field.{action}", actor=ctx.auth.user, request=request,
                 entity_type="candidate_site", entity_id=entity_id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details=details)


def _site(db, ctx, cid) -> CandidateSite:
    c = db.get(CandidateSite, cid)
    if c is None or c.project_id != ctx.project.id:
        raise NotFoundError("Candidate site not found")
    return c


def _asg_view(db, a: FieldAssignment) -> dict:
    c = db.get(CandidateSite, a.candidate_site_id)
    pt = to_shape(c.geom)
    return {"id": str(a.id), "candidate_site_id": str(c.id), "candidate_code": c.candidate_code,
            "structure_type": c.structure_type, "site_status": c.status,
            "latitude": pt.y, "longitude": pt.x, "assignee_id": str(a.assignee_id),
            "due_on": a.due_on.isoformat() if a.due_on else None, "purpose": a.purpose,
            "instructions": a.instructions, "status": a.status,
            "demonstration_site": c.is_demo}


class AssignIn(BaseModel):
    candidate_site_id: uuid.UUID
    assignee_id: uuid.UUID
    due_on: date | None = None
    purpose: str = Field(default="verification", max_length=40)
    instructions: str | None = Field(default=None, max_length=2000)


@router.post("/assignments", status_code=status.HTTP_201_CREATED)
def assign(body: AssignIn, request: Request, ctx: Assigner, db: DB):
    from app.permits.service import member_role
    c = _site(db, ctx, body.candidate_site_id)
    if not has_permission(member_role(db, ctx.project, body.assignee_id),
                          Permission.SURVEY_SUBMIT):
        raise ValidationAppError("The assignee must be a project member who can submit surveys")
    a = FieldAssignment(project_id=ctx.project.id, candidate_site_id=c.id,
                        assignee_id=body.assignee_id, assigned_by_id=ctx.auth.user.id,
                        due_on=body.due_on, purpose=body.purpose,
                        instructions=body.instructions)
    db.add(a)
    db.flush()
    _log(db, ctx, request, "assign", c.id, assignment=str(a.id), assignee=str(body.assignee_id))
    db.commit()
    return _asg_view(db, a)


@router.get("/assignments")
def assignments(ctx: Reader, db: DB, mine: bool = False, include_closed: bool = False):
    """For offline caching: visits with site coordinates."""
    q = select(FieldAssignment).where(FieldAssignment.project_id == ctx.project.id)
    if mine:
        q = q.where(FieldAssignment.assignee_id == ctx.auth.user.id)
    if not include_closed:
        q = q.where(FieldAssignment.status.notin_(("closed", "cancelled")))
    return {"assignments": [_asg_view(db, a) for a in db.scalars(
        q.order_by(FieldAssignment.due_on.nulls_last(), FieldAssignment.created_at))],
        "surveyor_id": str(ctx.auth.user.id), "fetched_at": datetime.now(UTC).isoformat()}


class SyncOp(BaseModel):
    op_id: uuid.UUID
    submission_id: uuid.UUID
    candidate_site_id: uuid.UUID | None = None
    assignment_id: uuid.UUID | None = None
    base_revision: int = Field(default=0, ge=0)
    changed_sections: list[str] | None = None
    captured_at: datetime | None = None
    surveyor_id: uuid.UUID | None = Field(default=None, description=(
        "Identity recorded on the device; must match the signed-in user"))
    data: dict[str, Any] = Field(default_factory=dict)


class SyncIn(BaseModel):
    device_id: str = Field(min_length=3, max_length=80)
    operations: list[SyncOp] = Field(max_length=200)


@router.post("/sync")
def sync(body: SyncIn, request: Request, ctx: Submitter, db: DB):
    """Apply queued device operations in order. Each returns created / updated / merged /
    duplicate / conflict / rejected; rejected and conflicting operations change nothing."""
    results = []
    for op in body.operations:
        d = op.model_dump(mode="json")
        d["device_id"] = body.device_id
        if op.surveyor_id and op.surveyor_id != ctx.auth.user.id:
            results.append({"op_id": str(op.op_id), "submission_id": str(op.submission_id),
                            "result": "rejected",
                            "error": "Recorded surveyor differs from the signed-in user"})
            continue
        with db.begin_nested():
            results.append(svc.apply_op(db, ctx.project, ctx.auth.user, ctx.role, d))
    counts: dict[str, int] = {}
    for r in results:
        counts[r["result"]] = counts.get(r["result"], 0) + 1
    _log(db, ctx, request, "sync", None, device=body.device_id, counts=counts)
    db.commit()
    return {"results": results, "counts": counts, "server_time": datetime.now(UTC).isoformat()}


@router.post("/submissions/{submission_id}/photos", status_code=status.HTTP_201_CREATED)
def upload_photo(submission_id: uuid.UUID, request: Request, ctx: Submitter, db: DB,
                 settings: Config, photo_id: Annotated[uuid.UUID, Form()],
                 file: Annotated[UploadFile, File()],
                 taken_at: Annotated[datetime | None, Form()] = None,
                 lat: Annotated[float | None, Form(ge=-90, le=90)] = None,
                 lon: Annotated[float | None, Form(ge=-180, le=180)] = None,
                 accuracy_m: Annotated[float | None, Form(ge=0)] = None,
                 caption: Annotated[str | None, Form(max_length=300)] = None):
    s = db.get(FieldSubmission, submission_id)
    if s is None or s.project_id != ctx.project.id:
        raise NotFoundError("Submission not found (sync it before its photos)")
    if s.surveyor_id != ctx.auth.user.id:
        raise ForbiddenError("Only the submitting surveyor can add photos")
    p, new = svc.store_photo(db, store_for(settings), s, photo_id, file.file,
                             file.filename or "photo.jpg", settings.max_upload_mb * 2 ** 20,
                             ctx.auth.user, {"taken_at": taken_at, "lat": lat, "lon": lon,
                                             "accuracy_m": accuracy_m, "caption": caption})
    if new:
        _log(db, ctx, request, "photo", s.candidate_site_id, photo=str(p.id), sha256=p.sha256)
    db.commit()
    return {**svc.photo_view(p), "stored": "new" if new else "already stored"}


@router.get("/photos/{photo_id}")
def get_photo(photo_id: uuid.UUID, ctx: Reader, db: DB, settings: Config):
    p = db.get(FieldPhoto, photo_id)
    s = db.get(FieldSubmission, p.submission_id) if p else None
    if s is None or s.project_id != ctx.project.id:
        raise NotFoundError("Photo not found")
    return FileResponse(store_for(settings).resolve(p.storage_uri), media_type=p.media_type)


@router.get("/sites/{candidate_id}")
def site(candidate_id: uuid.UUID, ctx: Reader, db: DB):
    c = _site(db, ctx, candidate_id)
    subs = list(db.scalars(select(FieldSubmission).where(
        FieldSubmission.candidate_site_id == c.id).order_by(FieldSubmission.captured_at)))
    photos = {s.id: list(db.scalars(select(FieldPhoto).where(FieldPhoto.submission_id == s.id)))
              for s in subs}
    decs = list(db.scalars(select(SiteDecision).where(SiteDecision.candidate_site_id == c.id)
                           .order_by(SiteDecision.decided_at)))
    return {"candidate_code": c.candidate_code, "site_status": c.status,
            "submissions": [svc.sub_view(s, photos[s.id]) for s in subs],
            "decisions": [{"id": str(d.id), "decision": d.decision, "reasons": d.reasons,
                           "officer_designation": d.officer_designation,
                           "decided_at": d.decided_at.isoformat(),
                           "recalculation": d.recalculation} for d in decs],
            "field_parameters": svc.field_params(db, c)[0]}


@router.get("/submissions")
def submissions(ctx: Reader, db: DB, status: str | None = None):
    q = select(FieldSubmission).where(FieldSubmission.project_id == ctx.project.id)
    if status:
        q = q.where(FieldSubmission.status == status)
    return [svc.sub_view(s) for s in db.scalars(q.order_by(FieldSubmission.captured_at.desc()))]


class DecisionIn(BaseModel):
    decision: str
    reasons: str = Field(min_length=5, max_length=4000)
    officer_designation: str = Field(min_length=3, max_length=200)


@router.post("/sites/{candidate_id}/decision", status_code=status.HTTP_201_CREATED)
def decision(candidate_id: uuid.UUID, body: DecisionIn, request: Request, ctx: Decider,
             db: DB):
    """Accept, reject or request reassessment of a site after field verification.
    Accepting re-runs the site's M12 and M19 evaluations with the accepted field values."""
    c = _site(db, ctx, candidate_id)
    d = svc.decide(db, ctx.project, c, body.decision, body.reasons, body.officer_designation,
                   ctx.auth.user)
    _log(db, ctx, request, "decision", c.id, decision=body.decision,
         recalculated=[r["kind"] for r in (d.recalculation or {}).get("rerun", [])])
    db.commit()
    return {"id": str(d.id), "decision": d.decision, "site_status": c.status,
            "submissions": d.submission_ids, "recalculation": d.recalculation}
