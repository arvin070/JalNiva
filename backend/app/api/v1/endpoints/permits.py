"""M31 permission and approval management APIs."""

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, Auth, Config, ProjectContext, require_project
from app.api.v1.endpoints.compliance import build as build_checklist
from app.api.v1.endpoints.recommendations import load_candidates
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission, has_permission
from app.models.geo import CandidateSite
from app.models.permits import PermitCase, PermitReminder
from app.permits import service as svc
from app.permits import workflow as wf
from app.services import audit, rulesets
from app.services.ingest import store_for

router = APIRouter(tags=["permission and approval workflow"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Manager = Annotated[ProjectContext, Depends(require_project(Permission.PERMIT_MANAGE))]


def _log(db, ctx, request, action, case_id, **details):
    audit.record(db, f"permits.{action}", actor=ctx.auth.user, request=request,
                 entity_type="permit_case", entity_id=case_id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details=details)


@router.get("/permits/workflow")
def workflow(auth: Auth):
    return {"stages": wf.STAGES, "open_stages": sorted(wf.OPEN),
            "actions": {a: {"from": sorted(f), "to": t, "permission": p.value}
                        for a, (f, t, p) in wf.TRANSITIONS.items()},
            "decision_outcomes": wf.OUTCOMES, "evidence_purposes": wf.EVIDENCE_PURPOSES,
            "notice": svc.NOTICE}


class FromChecklistIn(BaseModel):
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    registry_version: str | None = None
    project_facts: dict[str, Any] = Field(default_factory=dict)
    rule_ids: list[str] | None = Field(default=None, description="omit: every applicable or "
                                                                 "undetermined requirement")


@router.post("/projects/{project_id}/permit-cases/from-checklist",
             status_code=status.HTTP_201_CREATED)
def from_checklist(body: FromChecklistIn, request: Request, ctx: Manager, db: DB):
    """Open a case for each requirement the M18 checklist finds (skips open ones)."""
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    out, meta = build_checklist(db, ctx.project.id, cands, body.registry_version,
                                body.project_facts)
    reg, _ = rulesets.resolve(db, "permission_registry", meta["version"])
    rules = {r["id"]: r for r in reg["rules"]}
    created, skipped = [], []
    for cid, item in out.items():
        present = {i["rule_id"] for i in item["items"]}
        for it in item["items"]:
            if body.rule_ids and it["rule_id"] not in body.rule_ids:
                continue
            if svc.open_case_for(db, ctx.project.id, uuid.UUID(cid), it["rule_id"]):
                skipped.append({"candidate_id": cid, "rule_id": it["rule_id"],
                                "reason": "open case exists"})
                continue
            c = svc.create_case(db, ctx.project, meta["version"], rules[it["rule_id"]],
                                uuid.UUID(cid), it["applicability"],
                                [d for d in it["depends_on"] if d in present],
                                ctx.auth.user, ctx.role)
            _log(db, ctx, request, "opened", c.id, rule=c.rule_id, candidate=cid)
            created.append(c)
    db.commit()
    today = date.today()
    return {"registry": meta, "created": [svc.case_view(db, c, today) for c in created],
            "skipped": skipped, "notice": svc.NOTICE}


class CaseIn(BaseModel):
    rule_id: str
    candidate_site_id: uuid.UUID | None = Field(default=None, description="omit: project-wide")
    registry_version: str | None = None
    note: str | None = Field(default=None, max_length=1000,
                             description="required for a project-wide case: why it applies")


@router.post("/projects/{project_id}/permit-cases", status_code=status.HTTP_201_CREATED)
def open_case(body: CaseIn, request: Request, ctx: Manager, db: DB):
    reg, meta = rulesets.resolve(db, "permission_registry", body.registry_version)
    rule = svc.rule_of(db, meta["version"], body.rule_id)
    if body.candidate_site_id:
        cand = db.get(CandidateSite, body.candidate_site_id)
        if cand is None or cand.project_id != ctx.project.id:
            raise NotFoundError("Candidate not found")
        out, _ = build_checklist(db, ctx.project.id, [cand], meta["version"], {})
        item = out[str(cand.id)]
        it = next((i for i in item["items"] if i["rule_id"] == body.rule_id), None)
        if it is None:
            raise ValidationAppError(f"{body.rule_id} is not applicable to this candidate on "
                                     "the recorded facts")
        present = {i["rule_id"] for i in item["items"]}
        app, deps = it["applicability"], [d for d in it["depends_on"] if d in present]
    else:
        if not body.note:
            raise ValidationAppError("Say why this requirement applies project-wide (note)")
        app, deps = "declared", list(rule.get("depends_on", []))
    c = svc.create_case(db, ctx.project, meta["version"], rule, body.candidate_site_id, app,
                        deps, ctx.auth.user, ctx.role, body.note)
    _log(db, ctx, request, "opened", c.id, rule=c.rule_id)
    db.commit()
    return svc.case_view(db, c, date.today(), full=True)


@router.get("/projects/{project_id}/permit-cases")
def list_cases(ctx: Reader, db: DB, stage: str | None = None, department: str | None = None,
               candidate_id: uuid.UUID | None = None, mine: bool = False,
               as_of: date | None = None):
    q = select(PermitCase).where(PermitCase.project_id == ctx.project.id)
    if stage:
        q = q.where(PermitCase.stage == stage)
    if department:
        q = q.where(PermitCase.department == department)
    if candidate_id:
        q = q.where(PermitCase.candidate_site_id == candidate_id)
    if mine:
        q = q.where((PermitCase.assignee_id == ctx.auth.user.id)
                    | (PermitCase.reviewer_id == ctx.auth.user.id))
    day = as_of or date.today()
    return [svc.case_view(db, c, day) for c in db.scalars(q.order_by(PermitCase.created_at))]


@router.get("/projects/{project_id}/permit-cases/{case_id}")
def get_case(case_id: uuid.UUID, ctx: Reader, db: DB, as_of: date | None = None):
    return svc.case_view(db, svc.get_case(db, ctx.project.id, case_id), as_of or date.today(),
                         full=True)


class EvidenceRef(BaseModel):
    document_id: uuid.UUID
    version: int | None = Field(default=None, description="omit: current version")
    purpose: str | None = Field(default=None, description="omit: implied by the action")
    requirement_id: str | None = Field(default=None,
                                       description="for purpose required_document")
    note: str | None = Field(default=None, max_length=500)


class ActionIn(BaseModel):
    action: str
    remarks: str | None = Field(default=None, max_length=4000)
    # submission / resubmission
    submitted_on: date | None = None
    reference: str | None = Field(default=None, max_length=300)
    office: str | None = Field(default=None, max_length=300)
    mode: str | None = Field(default=None, max_length=60)
    dependency_override_reason: str | None = Field(default=None, max_length=1000)
    # department verification / objection
    event_date: date | None = None
    received_on: date | None = None
    summary: str | None = Field(default=None, max_length=4000)
    response_due_on: date | None = None
    deadline_source: str | None = Field(default=None, max_length=300)
    # decision
    outcome: str | None = None
    order_reference: str | None = Field(default=None, max_length=300)
    order_date: date | None = None
    issuing_officer_designation: str | None = Field(default=None, max_length=200)
    conditions: list[str] | None = None
    valid_until: date | None = None
    officer_designation: str | None = Field(default=None, max_length=200)
    # bookkeeping
    assignee_id: uuid.UUID | None = None
    reviewer_id: uuid.UUID | None = None
    authority_designation: str | None = Field(default=None, max_length=200)
    authority_office: str | None = Field(default=None, max_length=300)
    target_submission_on: date | None = None
    objection_response_due_on: date | None = None
    rule_dependencies: list[str] | None = None
    extra_dependencies: list[uuid.UUID] | None = None
    evidence: list[EvidenceRef] | None = None


@router.post("/projects/{project_id}/permit-cases/{case_id}/actions")
def act(case_id: uuid.UUID, body: ActionIn, request: Request, ctx: Reader, db: DB,
        settings: Config):
    """Apply one workflow action. Each action checks its own permission (see
    GET /permits/workflow); every action is appended to the case's immutable history."""
    case = svc.get_case(db, ctx.project.id, case_id, lock=True)
    data = body.model_dump(exclude={"action"})
    if body.evidence:
        data["evidence"] = [e.model_dump() for e in body.evidence]
    ev = svc.apply(db, store_for(settings), ctx.project, case, body.action, data,
                   ctx.auth.user, ctx.role)
    _log(db, ctx, request, body.action, case.id, seq=ev.seq, to=ev.to_stage,
         hash=ev.hash)
    db.commit()
    return svc.case_view(db, case, date.today(), full=True)


@router.post("/projects/{project_id}/permit-cases/{case_id}/evidence",
             status_code=status.HTTP_201_CREATED)
def upload_evidence(case_id: uuid.UUID, request: Request, ctx: Manager, db: DB,
                    settings: Config, file: Annotated[UploadFile, File()],
                    purpose: Annotated[str, Form()],
                    title: Annotated[str | None, Form(max_length=300)] = None,
                    requirement_id: Annotated[str | None, Form()] = None,
                    note: Annotated[str | None, Form(max_length=500)] = None):
    """Upload a file into the document organizer (folder by purpose) and pin it to the
    case. Uploading never changes the stage; record the step with /actions."""
    case = svc.get_case(db, ctx.project.id, case_id, lock=True)
    if case.stage == "withdrawn":
        raise ValidationAppError("The case is withdrawn")
    store = store_for(settings)
    d = svc.upload_document(db, store, ctx.project.id, ctx.role, ctx.auth.user, file.file,
                            file.filename or "evidence.bin",
                            title or file.filename or f"{case.rule_id} {purpose}", purpose,
                            settings.max_upload_mb * 1024 * 1024)
    db.flush()
    ev = svc.apply(db, store, ctx.project, case, "link_evidence", {"evidence": [{
        "document_id": d.id, "purpose": purpose, "requirement_id": requirement_id,
        "note": note}]}, ctx.auth.user, ctx.role)
    _log(db, ctx, request, "evidence", case.id, document=str(d.id), purpose=purpose,
         seq=ev.seq)
    db.commit()
    return {"document_id": str(d.id), "case": svc.case_view(db, case, date.today(),
                                                            full=True)}


@router.post("/projects/{project_id}/permit-cases/{case_id}/evidence/check")
def check_evidence(case_id: uuid.UUID, ctx: Reader, db: DB, settings: Config):
    case = svc.get_case(db, ctx.project.id, case_id)
    res = svc.check_evidence(db, store_for(settings), svc.latest_evidence(db, case.id))
    return {"checks": res, "all_ok": all(r["status"] == "ok" for r in res),
            "checked_at": datetime.now(UTC).isoformat()}


@router.get("/projects/{project_id}/permit-cases/{case_id}/history")
def history(case_id: uuid.UUID, ctx: Reader, db: DB):
    case = svc.get_case(db, ctx.project.id, case_id)
    return {"events": [svc.event_view(e) for e in svc.events(db, case.id)],
            "chain": svc.chain_status(db, case)}


class ReminderIn(BaseModel):
    remind_on: date
    note: str = Field(min_length=3, max_length=500)
    recipient_id: uuid.UUID | None = None


@router.post("/projects/{project_id}/permit-cases/{case_id}/reminders",
             status_code=status.HTTP_201_CREATED)
def add_reminder(case_id: uuid.UUID, body: ReminderIn, request: Request, ctx: Manager,
                 db: DB):
    case = svc.get_case(db, ctx.project.id, case_id)
    if body.recipient_id and svc.member_role(db, ctx.project, body.recipient_id) is None:
        raise ValidationAppError("The recipient is not a member of this project")
    r = PermitReminder(case_id=case.id, remind_on=body.remind_on, note=body.note,
                       recipient_id=body.recipient_id or case.assignee_id,
                       created_by_id=ctx.auth.user.id)
    db.add(r)
    db.flush()
    _log(db, ctx, request, "reminder", case.id, reminder=str(r.id),
         remind_on=body.remind_on.isoformat())
    db.commit()
    return {"id": str(r.id), "remind_on": r.remind_on.isoformat(),
            "recipient_id": str(r.recipient_id) if r.recipient_id else None}


@router.post("/projects/{project_id}/permit-reminders/{reminder_id}/dismiss")
def dismiss_reminder(reminder_id: uuid.UUID, request: Request, ctx: Reader, db: DB):
    r = db.get(PermitReminder, reminder_id)
    case = db.get(PermitCase, r.case_id) if r else None
    if r is None or case is None or case.project_id != ctx.project.id:
        raise NotFoundError("Reminder not found")
    if ctx.auth.user.id not in (r.recipient_id, r.created_by_id) and not \
            has_permission(ctx.role, Permission.PERMIT_MANAGE):
        raise ForbiddenError("Only the recipient, its creator or a case manager can "
                                 "dismiss a reminder")
    r.dismissed_at, r.dismissed_by_id = datetime.now(UTC), ctx.auth.user.id
    _log(db, ctx, request, "reminder_dismissed", case.id, reminder=str(r.id))
    db.commit()
    return {"id": str(r.id), "dismissed_at": r.dismissed_at.isoformat()}


@router.get("/projects/{project_id}/permit-reminders")
def list_reminders(ctx: Reader, db: DB, as_of: date | None = None,
                   lead_days: Annotated[int, Query(ge=0, le=90)] = 7, mine: bool = False):
    day = as_of or date.today()
    return {"as_of": day.isoformat(), "lead_days": lead_days,
            "reminders": svc.reminders(db, ctx.project.id, day, lead_days,
                                       ctx.auth.user.id if mine else None),
            "note": "In-app reminders only; nothing is sent outside the platform."}


@router.get("/projects/{project_id}/permit-dashboard")
def dashboard(ctx: Reader, db: DB, as_of: date | None = None):
    return svc.dashboard(db, ctx.project.id, as_of or date.today())
