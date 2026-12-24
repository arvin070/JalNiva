"""M26 Schedule-of-Rates database and indicative construction cost estimates."""

import hashlib
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, AuthContext, ProjectContext, require_org_permission, require_project
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.costing import charts
from app.costing import service as svc
from app.models.boq import BoqDocument
from app.models.costing import CostCalculation, CostEstimate, RateAdjustment, RateSchedule
from app.services import audit

org_router = APIRouter(prefix="/organizations/{organization_id}", tags=["schedule of rates"])
router = APIRouter(prefix="/projects/{project_id}/cost-estimates", tags=["cost estimates"])

Member = Annotated[AuthContext, Depends(require_org_permission(Permission.PROJECT_READ))]
RateManager = Annotated[AuthContext, Depends(require_org_permission(Permission.RATES_MANAGE))]
RateVerifier = Annotated[AuthContext, Depends(require_org_permission(Permission.RATES_VERIFY))]
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Writer = Annotated[ProjectContext, Depends(require_project(Permission.STRUCTURE_WRITE))]
Reviewer = Annotated[ProjectContext, Depends(require_project(Permission.DESIGN_REVIEW))]


def _olog(db, auth, request, org_id, action, entity_type, entity_id, **details):
    audit.record(db, action, actor=auth.user, request=request, entity_type=entity_type,
                 entity_id=entity_id, organization_id=org_id, details=details)


def _schedule(db, org_id, sid) -> RateSchedule:
    s = db.get(RateSchedule, sid)
    if s is None or s.organization_id != org_id:
        raise NotFoundError("Rate schedule not found")
    return s


# ---------------------------------------------------------------- schedules ------------

class ScheduleMeta(BaseModel):
    schedule_type: Literal["government_sor", "local_quotation"]
    name: str = Field(min_length=3, max_length=200)
    authority: str = Field(min_length=2, max_length=200,
                           description="Issuing department, or the quoting business")
    region: str = Field(min_length=2, max_length=120)
    reference: str = Field(min_length=3, max_length=300,
                           description="Order / circular no., or quotation reference")
    currency: str = Field(default="INR", min_length=3, max_length=3)
    effective_from: date
    effective_to: date | None = None
    source: dict[str, Any] = Field(default_factory=dict, description=(
        "government_sor: document (title), url / file; local_quotation: supplier "
        "(business name), quotation_date, verified_by_site_visit …"))
    notes: str | None = None


class ItemIn(BaseModel):
    code: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=2, max_length=500)
    category: str
    unit: str = Field(min_length=1, max_length=30)
    unit_qty: float = Field(default=1.0, gt=0, description="rate is per this many units")
    rate: float = Field(ge=0)
    includes: list[str] = Field(default_factory=list)
    source_ref: str = Field(min_length=1, max_length=300)
    notes: str | None = None


class ScheduleIn(ScheduleMeta):
    items: list[ItemIn] = Field(min_length=1)


@org_router.get("/rate-schedules")
def list_schedules(organization_id: uuid.UUID, auth: Member, db: DB,
                   schedule_type: str | None = None,
                   status_: Annotated[str | None, Query(alias="status")] = None,
                   region: str | None = None):
    q = select(RateSchedule).where(RateSchedule.organization_id == organization_id)
    if schedule_type:
        q = q.where(RateSchedule.schedule_type == schedule_type)
    if status_:
        q = q.where(RateSchedule.status == status_)
    if region:
        q = q.where(RateSchedule.region == region)
    return [svc.schedule_view(db, s, items=False)
            for s in db.scalars(q.order_by(RateSchedule.series, RateSchedule.version))]


@org_router.post("/rate-schedules", status_code=status.HTTP_201_CREATED)
def create_schedule(organization_id: uuid.UUID, body: ScheduleIn, request: Request,
                    auth: RateManager, db: DB):
    s = svc.create_schedule(db, organization_id, body.model_dump(exclude={"items"}),
                            [i.model_dump() for i in body.items], auth.user.id)
    _olog(db, auth, request, organization_id, "rates.import", "rate_schedule", s.id,
          items=len(body.items), schedule_type=s.schedule_type, version=s.version)
    db.commit()
    return svc.schedule_view(db, s)


@org_router.post("/rate-schedules/import", status_code=status.HTTP_201_CREATED)
async def import_schedule(organization_id: uuid.UUID, request: Request, auth: RateManager,
                          db: DB, file: Annotated[UploadFile, File()],
                          meta: Annotated[str, Form(description="ScheduleMeta as JSON")]):
    """Import a CSV / XLSX rate file (columns: code, description, category, unit, rate,
    unit_qty, includes, source_ref, notes) with its schedule metadata."""
    m = ScheduleMeta.model_validate_json(meta)
    data = await file.read()
    rows = svc.parse_upload(file.filename or "", data)
    src = {**m.source, "file": {"name": file.filename,
                                "sha256": hashlib.sha256(data).hexdigest(),
                                "bytes": len(data)}}
    s = svc.create_schedule(db, organization_id, {**m.model_dump(), "source": src}, rows,
                            auth.user.id)
    _olog(db, auth, request, organization_id, "rates.import", "rate_schedule", s.id,
          items=len(rows), file=src["file"], version=s.version)
    db.commit()
    return svc.schedule_view(db, s)


@org_router.post("/rate-schedules/demonstration", status_code=status.HTTP_201_CREATED)
def create_demonstration(organization_id: uuid.UUID, request: Request, auth: RateManager,
                         db: DB):
    """The bundled, explicitly labelled DEMONSTRATION rate set."""
    s = svc.create_demonstration(db, organization_id, auth.user.id)
    _olog(db, auth, request, organization_id, "rates.demonstration", "rate_schedule", s.id)
    db.commit()
    return svc.schedule_view(db, s)


@org_router.get("/rate-schedules/{schedule_id}")
def get_schedule(organization_id: uuid.UUID, schedule_id: uuid.UUID, auth: Member, db: DB):
    return svc.schedule_view(db, _schedule(db, organization_id, schedule_id))


class ItemEdit(BaseModel):
    reason: str = Field(min_length=5)
    description: str | None = None
    category: str | None = None
    unit: str | None = None
    unit_qty: float | None = Field(default=None, gt=0)
    rate: float | None = Field(default=None, ge=0)
    includes: list[str] | None = None
    source_ref: str | None = None
    notes: str | None = None


@org_router.put("/rate-schedules/{schedule_id}/items/{code}")
def edit_item(organization_id: uuid.UUID, schedule_id: uuid.UUID, code: str, body: ItemEdit,
              request: Request, auth: RateManager, db: DB):
    s = _schedule(db, organization_id, schedule_id)
    changes = body.model_dump(exclude={"reason"}, exclude_none=True)
    it = svc.edit_item(db, s, code, changes, body.reason, auth.user.id)
    _olog(db, auth, request, organization_id, "rates.item_edit", "rate_schedule", s.id,
          code=code, changed=it.history[-1]["changed"])
    db.commit()
    return svc.schedule_view(db, s)


class VerifyIn(BaseModel):
    notes: str = Field(min_length=10, description="What the rates were checked against")


@org_router.post("/rate-schedules/{schedule_id}/verify")
def verify_schedule(organization_id: uuid.UUID, schedule_id: uuid.UUID, body: VerifyIn,
                    request: Request, auth: RateVerifier, db: DB):
    s = _schedule(db, organization_id, schedule_id)
    sup = svc.verify_schedule(db, s, auth.user.id, body.notes)
    _olog(db, auth, request, organization_id, "rates.verify", "rate_schedule", s.id,
          superseded=sup)
    db.commit()
    return {**svc.schedule_view(db, s), "superseded": sup}


class VersionIn(BaseModel):
    effective_from: date
    effective_to: date | None = None
    reference: str | None = Field(default=None, min_length=3)
    source: dict[str, Any] | None = None
    notes: str | None = None


@org_router.post("/rate-schedules/{schedule_id}/versions", status_code=status.HTTP_201_CREATED)
def new_version(organization_id: uuid.UUID, schedule_id: uuid.UUID, body: VersionIn,
                request: Request, auth: RateManager, db: DB):
    """Copy a schedule into a new draft version (e.g. a revised SOR) to edit and verify."""
    s = _schedule(db, organization_id, schedule_id)
    n = svc.new_version(db, s, body.model_dump(), auth.user.id)
    _olog(db, auth, request, organization_id, "rates.new_version", "rate_schedule", n.id,
          from_version=s.version, version=n.version)
    db.commit()
    return svc.schedule_view(db, n)


class AdjustmentIn(BaseModel):
    name: str = Field(min_length=3, max_length=200)
    target_region: str = Field(min_length=2, max_length=120)
    base_region: str | None = None
    category: str | None = None
    schedule_type: str | None = None
    factor: float
    effective_from: date
    effective_to: date | None = None
    source: str = Field(min_length=5, max_length=300)


@org_router.get("/rate-adjustments")
def list_adjustments(organization_id: uuid.UUID, auth: Member, db: DB):
    return [svc.adjustment_view(a) for a in db.scalars(select(RateAdjustment).where(
        RateAdjustment.organization_id == organization_id).order_by(RateAdjustment.created_at))]


@org_router.post("/rate-adjustments", status_code=status.HTTP_201_CREATED)
def create_adjustment(organization_id: uuid.UUID, body: AdjustmentIn, request: Request,
                      auth: RateManager, db: DB):
    a = RateAdjustment(organization_id=organization_id, created_by_id=auth.user.id,
                       status="draft", **svc.check_adjustment(body.model_dump()))
    db.add(a)
    db.flush()
    _olog(db, auth, request, organization_id, "rates.adjustment", "rate_adjustment", a.id,
          factor=a.factor, target_region=a.target_region)
    db.commit()
    return svc.adjustment_view(a)


@org_router.post("/rate-adjustments/{adjustment_id}/verify")
def verify_adjustment(organization_id: uuid.UUID, adjustment_id: uuid.UUID, request: Request,
                      auth: RateVerifier, db: DB):
    a = db.get(RateAdjustment, adjustment_id)
    if a is None or a.organization_id != organization_id:
        raise NotFoundError("Adjustment not found")
    if a.created_by_id == auth.user.id:
        raise ForbiddenError("An adjustment must be verified by someone other than its author")
    a.status, a.verified_by_id, a.verified_at = "verified", auth.user.id, datetime.now(UTC)
    _olog(db, auth, request, organization_id, "rates.adjustment_verify", "rate_adjustment",
          a.id)
    db.commit()
    return svc.adjustment_view(a)


# ---------------------------------------------------------------- estimates ------------

class RateRef(BaseModel):
    schedule_id: uuid.UUID
    code: str


class Mapping(BaseModel):
    rate: RateRef
    alternatives: list[RateRef] = Field(default_factory=list)
    cost_category: str | None = None


class LandLine(BaseModel):
    code: str = Field(min_length=2, max_length=20)
    description: str = Field(min_length=3, max_length=300)
    area_m2: dict[str, Any] | None = Field(default=None, description="{value, source}")
    area_from: Literal["water_storage"] | None = None
    rate: RateRef
    alternatives: list[RateRef] = Field(default_factory=list)


def _land(lines: list[LandLine]) -> list[dict]:
    out = []
    for ln in lines:
        if (ln.area_m2 is None) == (ln.area_from is None):
            raise ValidationAppError(f"{ln.code}: give exactly one of area_m2 or area_from")
        if ln.area_m2 is not None and (ln.area_m2.get("value") is None
                                       or not ln.area_m2.get("source")):
            raise ValidationAppError(f"{ln.code}: area_m2 needs value and source")
        out.append(ln.model_dump(mode="json"))
    return out


class EstimateIn(BaseModel):
    boq_id: uuid.UUID
    title: str | None = None
    region: str = Field(min_length=2, max_length=120)
    price_date: date | None = None
    mappings: dict[str, Mapping] = Field(default_factory=dict)
    land: list[LandLine] = Field(default_factory=list)
    parameters: dict[str, dict[str, Any]] = Field(default_factory=dict)


def _est(db, ctx, eid) -> CostEstimate:
    e = db.get(CostEstimate, eid)
    if e is None or e.project_id != ctx.project.id:
        raise NotFoundError("Cost estimate not found in this project")
    return e


def _plog(db, ctx, request, action, e, **details):
    audit.record(db, action, actor=ctx.auth.user, request=request, entity_type="cost_estimate",
                 entity_id=e.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"run": e.calculation_run, **details})


@router.post("", status_code=status.HTTP_201_CREATED)
def create_estimate(body: EstimateIn, request: Request, ctx: Writer, db: DB):
    boq = db.get(BoqDocument, body.boq_id)
    if boq is None or boq.project_id != ctx.project.id:
        raise NotFoundError("BOQ not found in this project")
    e = CostEstimate(project_id=ctx.project.id, boq_document_id=boq.id,
                     boq_revision=boq.revision, title=body.title or f"Cost – {boq.title}",
                     region=body.region, price_date=body.price_date or date.today(),
                     mappings={k: m.model_dump(mode="json") for k, m in body.mappings.items()},
                     land=_land(body.land), parameters=svc.check_parameters(body.parameters),
                     result={}, created_by_id=ctx.auth.user.id)
    db.add(e)
    db.flush()
    svc.run(db, e, ctx.project.organization_id, ctx.auth.user.id, "created")
    _plog(db, ctx, request, "cost.create", e, boq_id=str(boq.id))
    db.commit()
    return svc.view(db, e)


@router.get("")
def list_estimates(ctx: Reader, db: DB, boq_id: uuid.UUID | None = None):
    q = select(CostEstimate).where(CostEstimate.project_id == ctx.project.id)
    if boq_id:
        q = q.where(CostEstimate.boq_document_id == boq_id)
    return [{"id": str(e.id), "title": e.title, "status": e.status,
             "boq_document_id": str(e.boq_document_id), "label": e.result.get("label"),
             "capital": e.result.get("capital"), "calculation_run": e.calculation_run,
             "stale": svc.stale_reasons(db, e)}
            for e in db.scalars(q.order_by(CostEstimate.created_at))]


@router.get("/{estimate_id}")
def get_estimate(estimate_id: uuid.UUID, ctx: Reader, db: DB):
    return svc.view(db, _est(db, ctx, estimate_id))


class EstimateEdit(BaseModel):
    region: str | None = Field(default=None, min_length=2)
    price_date: date | None = None
    mappings: dict[str, Mapping | None] = Field(default_factory=dict, description="null removes")
    land: list[LandLine] | None = None
    parameters: dict[str, dict[str, Any] | None] = Field(default_factory=dict)
    reason: str = Field(default="inputs edited", min_length=3)


def _unreview(e: CostEstimate):
    e.status, e.reviewed_by_id, e.reviewed_at = "draft", None, None


@router.put("/{estimate_id}")
def edit_estimate(estimate_id: uuid.UUID, body: EstimateEdit, request: Request, ctx: Writer,
                  db: DB):
    e = _est(db, ctx, estimate_id)
    if body.region:
        e.region = body.region
    if body.price_date:
        e.price_date = body.price_date
    maps = dict(e.mappings)
    for k, m in body.mappings.items():
        if m is None:
            maps.pop(k, None)
        else:
            maps[k] = m.model_dump(mode="json")
    params = dict(e.parameters)
    for k, p in body.parameters.items():
        if p is None:
            params.pop(k, None)
        else:
            params.update(svc.check_parameters({k: p}))
    e.mappings, e.parameters = maps, params
    if body.land is not None:
        e.land = _land(body.land)
    _unreview(e)
    svc.run(db, e, ctx.project.organization_id, ctx.auth.user.id, body.reason)
    _plog(db, ctx, request, "cost.edit", e, reason=body.reason)
    db.commit()
    return svc.view(db, e)


@router.post("/{estimate_id}/recalculate")
def recalculate(estimate_id: uuid.UUID, request: Request, ctx: Writer, db: DB):
    """Re-price with the current BOQ, rates and adjustments; the run is stored."""
    e = _est(db, ctx, estimate_id)
    reasons = svc.stale_reasons(db, e)
    _unreview(e)
    svc.run(db, e, ctx.project.organization_id, ctx.auth.user.id,
            "recalculate: " + ("; ".join(reasons) or "requested"))
    _plog(db, ctx, request, "cost.recalculate", e, stale=reasons)
    db.commit()
    return svc.view(db, e)


@router.get("/{estimate_id}/calculations")
def calculations(estimate_id: uuid.UUID, ctx: Reader, db: DB):
    e = _est(db, ctx, estimate_id)
    return [{"run": c.run, "reason": c.reason, "at": c.created_at.isoformat(),
             "by": str(c.created_by_id) if c.created_by_id else None, "inputs": c.inputs,
             "label": c.result.get("label"), "capital": c.result.get("capital")}
            for c in db.scalars(select(CostCalculation).where(
                CostCalculation.estimate_id == e.id).order_by(CostCalculation.run))]


@router.get("/{estimate_id}/calculations/{run}")
def calculation(estimate_id: uuid.UUID, run: int, ctx: Reader, db: DB):
    e = _est(db, ctx, estimate_id)
    c = db.scalar(select(CostCalculation).where(CostCalculation.estimate_id == e.id,
                                                CostCalculation.run == run))
    if c is None:
        raise NotFoundError("Calculation run not found")
    return {"run": c.run, "reason": c.reason, "at": c.created_at.isoformat(),
            "inputs": c.inputs, "result": c.result}


@router.get("/{estimate_id}/charts/{chart}.svg")
def chart(estimate_id: uuid.UUID, chart: Literal["breakdown", "lifecycle"], ctx: Reader,
          db: DB):
    e = _est(db, ctx, estimate_id)
    fn, title = {"breakdown": (charts.breakdown, f"Cost breakdown — {e.title}"),
                 "lifecycle": (charts.lifecycle, f"Lifecycle cost — {e.title}")}[chart]
    return Response(fn(e.result, title), media_type="image/svg+xml")


@router.post("/{estimate_id}/submit")
def submit(estimate_id: uuid.UUID, request: Request, ctx: Writer, db: DB):
    e = _est(db, ctx, estimate_id)
    if svc.stale_reasons(db, e):
        raise ValidationAppError("Inputs changed since the last run; recalculate first")
    e.status = "submitted"
    _plog(db, ctx, request, "cost.submit", e)
    db.commit()
    return svc.view(db, e)


class ReviewIn(BaseModel):
    decision: Literal["reviewed", "changes_requested"]
    notes: str = Field(min_length=5)


@router.post("/{estimate_id}/review")
def review(estimate_id: uuid.UUID, body: ReviewIn, request: Request, ctx: Reviewer, db: DB):
    e = _est(db, ctx, estimate_id)
    if e.status != "submitted":
        raise ValidationAppError("Only a submitted estimate can be reviewed")
    if e.created_by_id == ctx.auth.user.id:
        raise ForbiddenError("An estimate must be reviewed by someone other than its author")
    if body.decision == "reviewed" and e.result.get("contains_demonstration_rates"):
        raise ValidationAppError("An estimate priced with DEMONSTRATION rates cannot be "
                                 "marked reviewed")
    e.status = body.decision
    e.reviewed_by_id, e.reviewed_at = ctx.auth.user.id, datetime.now(UTC)
    e.review_notes = body.notes
    _plog(db, ctx, request, "cost.review", e, decision=body.decision)
    db.commit()
    return svc.view(db, e)
