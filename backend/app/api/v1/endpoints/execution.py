"""M28 preliminary execution planning, readiness gates and the Execution Planning Agent."""

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agents import execution_planning
from app.agents.base import AgentContext
from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.execution import charts
from app.execution import service as svc
from app.models.boq import BoqDocument
from app.models.execution import ExecutionPlan, ExecutionRecord
from app.services import audit, rulesets

rulesets.register_validator("execution_template", svc.validate_template)

router = APIRouter(prefix="/projects/{project_id}", tags=["execution planning"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Planner = Annotated[ProjectContext, Depends(require_project(Permission.STRUCTURE_WRITE))]
Officer = Annotated[ProjectContext, Depends(require_project(Permission.COMPLIANCE_VERIFY))]


class Stage(BaseModel):
    stage: int = Field(ge=1)
    amount: float | None = Field(default=None, ge=0)
    planned_release_date: date | None = None
    source: str = Field(min_length=3)


class PlanIn(BaseModel):
    design_id: uuid.UUID
    boq_id: uuid.UUID | None = None
    cost_estimate_id: uuid.UUID | None = None
    title: str | None = None
    template_version: str | None = None
    start_date: date
    parameters: dict[str, dict[str, Any]] = Field(default_factory=dict)
    budget_stages: list[Stage] = Field(default_factory=list)


def _plan(db, ctx, pid) -> ExecutionPlan:
    p = db.get(ExecutionPlan, pid)
    if p is None or p.project_id != ctx.project.id:
        raise NotFoundError("Execution plan not found in this project")
    return p


def _log(db, ctx, request, action, p, **details):
    audit.record(db, action, actor=ctx.auth.user, request=request, entity_type="execution_plan",
                 entity_id=p.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"revision": p.revision, **details})


def _view(db, p: ExecutionPlan, with_readiness: bool = True) -> dict:
    out = {"id": str(p.id), "title": p.title, "revision": p.revision,
           "design_record_id": str(p.design_record_id),
           "boq_document_id": str(p.boq_document_id),
           "cost_estimate_id": str(p.cost_estimate_id) if p.cost_estimate_id else None,
           "start_date": p.start_date.isoformat(), "parameters": p.parameters,
           "budget_stages": p.budget_stages, "stale": svc.stale(db, p), "plan": p.result,
           "history": p.history}
    if with_readiness:
        out["readiness"] = svc.readiness(db, p)
    return out


def _rebuild(db, p: ExecutionPlan, user_id, reason: str):
    p.result = svc.build(db, p)
    boq = db.get(BoqDocument, p.boq_document_id)
    p.boq_revision = boq.revision
    p.updated_at = datetime.now(UTC)
    p.history = [*p.history, {"revision": p.revision, "at": p.updated_at.isoformat(),
                              "by": str(user_id), "reason": reason,
                              "finish_date": p.result["finish_date"]}]


@router.post("/execution-plans", status_code=status.HTTP_201_CREATED)
def create_plan(body: PlanIn, request: Request, ctx: Planner, db: DB):
    rec, boq, est = svc.plan_for(db, ctx.project.id, body.design_id, body.boq_id,
                                 body.cost_estimate_id)
    _, content, meta = svc.template(db, body.template_version, rec.structure_type)
    p = ExecutionPlan(project_id=ctx.project.id, design_record_id=rec.id,
                      boq_document_id=boq.id, boq_revision=boq.revision,
                      cost_estimate_id=est.id if est else None,
                      template_version=meta["version"],
                      title=body.title or f"Execution plan – {rec.title}",
                      start_date=body.start_date,
                      parameters=svc.check_parameters(content, body.parameters),
                      budget_stages=svc.check_stages(
                          [s.model_dump(mode="json") for s in body.budget_stages]),
                      result={}, history=[], created_by_id=ctx.auth.user.id)
    db.add(p)
    db.flush()
    _rebuild(db, p, ctx.auth.user.id, "created")
    _log(db, ctx, request, "execution.create", p, design_id=str(rec.id))
    db.commit()
    return _view(db, p)


@router.get("/execution-plans")
def list_plans(ctx: Reader, db: DB):
    return [{"id": str(p.id), "title": p.title, "revision": p.revision,
             "design_record_id": str(p.design_record_id),
             "finish_date": p.result.get("finish_date"), "complete": p.result.get("complete"),
             "stale": svc.stale(db, p)}
            for p in db.scalars(select(ExecutionPlan).where(
                ExecutionPlan.project_id == ctx.project.id).order_by(ExecutionPlan.created_at))]


@router.get("/execution-plans/{plan_id}")
def get_plan(plan_id: uuid.UUID, ctx: Reader, db: DB):
    return _view(db, _plan(db, ctx, plan_id))


class PlanEdit(BaseModel):
    start_date: date | None = None
    parameters: dict[str, dict[str, Any] | None] = Field(default_factory=dict)
    budget_stages: list[Stage] | None = None
    reason: str = Field(default="inputs edited", min_length=3)


@router.put("/execution-plans/{plan_id}")
def edit_plan(plan_id: uuid.UUID, body: PlanEdit, request: Request, ctx: Planner, db: DB):
    p = _plan(db, ctx, plan_id)
    rec = svc.plan_for(db, ctx.project.id, p.design_record_id, p.boq_document_id, None)[0]
    _, content, _ = svc.template(db, p.template_version, rec.structure_type)
    params = dict(p.parameters)
    for k, v in body.parameters.items():
        if v is None:
            params.pop(k, None)
        else:
            params.update(svc.check_parameters(content, {k: v}))
    p.parameters = params
    if body.start_date:
        p.start_date = body.start_date
    if body.budget_stages is not None:
        p.budget_stages = svc.check_stages([s.model_dump(mode="json")
                                            for s in body.budget_stages])
    p.revision += 1
    _rebuild(db, p, ctx.auth.user.id, body.reason)
    _log(db, ctx, request, "execution.edit", p, reason=body.reason)
    db.commit()
    return _view(db, p)


@router.post("/execution-plans/{plan_id}/regenerate")
def regenerate(plan_id: uuid.UUID, request: Request, ctx: Planner, db: DB):
    """Rebuild from the current BOQ (e.g. after a design change)."""
    p = _plan(db, ctx, plan_id)
    reasons = svc.stale(db, p)
    p.revision += 1
    _rebuild(db, p, ctx.auth.user.id, "regenerate: " + ("; ".join(reasons) or "requested"))
    _log(db, ctx, request, "execution.regenerate", p, stale=reasons)
    db.commit()
    return _view(db, p)


@router.get("/execution-plans/{plan_id}/gantt.svg")
def gantt(plan_id: uuid.UUID, ctx: Reader, db: DB):
    p = _plan(db, ctx, plan_id)
    return Response(charts.gantt(p.result, svc.readiness(db, p), p.title, date.today()),
                    media_type="image/svg+xml")


@router.get("/execution-plans/{plan_id}/maintenance")
def maintenance(plan_id: uuid.UUID, ctx: Reader, db: DB, years: int | None = None):
    return svc.maintenance(db, _plan(db, ctx, plan_id), years)


@router.get("/execution-plans/{plan_id}/maintenance.ics")
def maintenance_ics(plan_id: uuid.UUID, ctx: Reader, db: DB, years: int | None = None):
    p = _plan(db, ctx, plan_id)
    return Response(svc.to_ics(p, svc.maintenance(db, p, years)), media_type="text/calendar",
                    headers={"Content-Disposition":
                             f'attachment; filename="maintenance_{plan_id.hex[:8]}.ics"'})


class RecordIn(BaseModel):
    record_type: Literal["technical_sanction", "administrative_approval", "budget_release",
                         "work_order", "inspection", "progress"]
    task_id: str | None = None
    stage: int | None = Field(default=None, ge=1)
    outcome: str | None = None
    amount: float | None = Field(default=None, ge=0)
    reference: str = Field(min_length=3, description="Order / proceedings / MB / file no.")
    officer_designation: str | None = None
    record_date: date
    notes: str | None = None


OFFICER_TYPES = ("technical_sanction", "administrative_approval", "budget_release",
                 "work_order", "inspection")


def _add_record(db, ctx, request, p: ExecutionPlan, body: RecordIn) -> dict:
    tasks = {t["id"]: t for t in p.result.get("tasks", [])}
    if body.record_type in ("inspection", "progress"):
        t = tasks.get(body.task_id or "")
        if t is None:
            raise ValidationAppError("task_id must name a task of this plan")
        rd = svc.readiness(db, p)["tasks"][t["id"]]
        if body.record_type == "inspection":
            if not t["inspection"]:
                raise ValidationAppError("This task is not an inspection milestone")
            if body.outcome not in ("passed", "failed"):
                raise ValidationAppError("inspection outcome: passed or failed")
            if rd["status"] == "blocked":
                raise ValidationAppError("Inspection cannot be recorded yet",
                                         details={"blockers": rd["blockers"]})
        else:
            if t["kind"] == "milestone":
                raise ValidationAppError("Milestones are closed by an inspection record")
            if body.outcome not in ("started", "completed"):
                raise ValidationAppError("progress outcome: started or completed")
            if body.outcome == "started" and rd["status"] != "ready_to_start":
                raise ValidationAppError(
                    f"{t['id']} is not ready to start ({rd['status']})",
                    details={"blockers": rd["blockers"]})
            if body.outcome == "completed" and rd["status"] != "in_progress":
                raise ValidationAppError(f"{t['id']} must be started before completion")
    if body.record_type == "budget_release" and body.stage is None:
        raise ValidationAppError("budget_release needs stage")
    if body.record_type in OFFICER_TYPES and not body.officer_designation:
        raise ValidationAppError("officer_designation is required for this record")
    r = ExecutionRecord(plan_id=p.id, recorded_by_id=ctx.auth.user.id, status="valid",
                        **body.model_dump())
    db.add(r)
    db.flush()
    _log(db, ctx, request, f"execution.record.{body.record_type}", p,
         record_id=str(r.id), task_id=body.task_id, outcome=body.outcome)
    db.commit()
    return {"id": str(r.id), **body.model_dump(mode="json"),
            "readiness": svc.readiness(db, p)}


@router.post("/execution-plans/{plan_id}/approvals", status_code=status.HTTP_201_CREATED)
def add_officer_record(plan_id: uuid.UUID, body: RecordIn, request: Request, ctx: Officer,
                       db: DB):
    """Technical sanction, administrative approval, budget release, work order or
    inspection — entered by an authorised officer with its reference."""
    if body.record_type not in OFFICER_TYPES:
        raise ValidationAppError("Use /progress for progress records")
    return _add_record(db, ctx, request, _plan(db, ctx, plan_id), body)


@router.post("/execution-plans/{plan_id}/progress", status_code=status.HTTP_201_CREATED)
def add_progress(plan_id: uuid.UUID, body: RecordIn, request: Request, ctx: Planner, db: DB):
    """Mark a task started (only when ready) or completed."""
    if body.record_type != "progress":
        raise ValidationAppError("record_type must be progress")
    return _add_record(db, ctx, request, _plan(db, ctx, plan_id), body)


@router.get("/execution-plans/{plan_id}/records")
def list_records(plan_id: uuid.UUID, ctx: Reader, db: DB):
    p = _plan(db, ctx, plan_id)
    return [{"id": str(r.id), "record_type": r.record_type, "task_id": r.task_id,
             "stage": r.stage, "outcome": r.outcome, "amount": r.amount,
             "reference": r.reference, "officer_designation": r.officer_designation,
             "record_date": r.record_date.isoformat(), "status": r.status,
             "notes": r.notes, "revoked_reason": r.revoked_reason}
            for r in svc.records(db, p, valid_only=False)]


class RevokeIn(BaseModel):
    reason: str = Field(min_length=5)


@router.post("/execution-plans/{plan_id}/records/{record_id}/revoke")
def revoke(plan_id: uuid.UUID, record_id: uuid.UUID, body: RevokeIn, request: Request,
           ctx: Officer, db: DB):
    p = _plan(db, ctx, plan_id)
    r = db.get(ExecutionRecord, record_id)
    if r is None or r.plan_id != p.id:
        raise NotFoundError("Record not found")
    r.status, r.revoked_reason = "revoked", body.reason
    _log(db, ctx, request, "execution.record.revoke", p, record_id=str(r.id))
    db.commit()
    return {"id": str(r.id), "status": r.status, "readiness": svc.readiness(db, p)}


class AgentCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/agents/execution-planning")
def describe_agent(ctx: Reader):
    return execution_planning.agent.describe()


@router.post("/agents/execution-planning")
def call_agent(body: AgentCall, ctx: Reader, db: DB, settings: Config):
    return execution_planning.agent.call(
        AgentContext(db, ctx.project.id, ctx.auth.user.id, settings), body.tool, body.arguments)
