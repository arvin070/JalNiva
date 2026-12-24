"""M25 preliminary Bill of Quantities APIs."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, ProjectContext, require_project
from app.boq import engine as be
from app.boq import service as svc
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.models.boq import BoqDocument, BoqItem
from app.models.design import DesignRecord
from app.services import audit, rulesets

rulesets.register_validator("boq_template", be.validate_template)

router = APIRouter(prefix="/projects/{project_id}/boq", tags=["bill of quantities"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Writer = Annotated[ProjectContext, Depends(require_project(Permission.STRUCTURE_WRITE))]
Reviewer = Annotated[ProjectContext, Depends(require_project(Permission.DESIGN_REVIEW))]


class Rate(BaseModel):
    value: float = Field(ge=0)
    source: str = Field(min_length=3, description="e.g. the schedule of rates and item no.")


class CreateIn(BaseModel):
    design_id: uuid.UUID
    title: str | None = None
    template_version: str | None = None
    parameters: dict[str, dict[str, Any]] = Field(default_factory=dict)
    rates: dict[str, Rate] = Field(default_factory=dict)


def _doc(db, ctx, boq_id) -> BoqDocument:
    d = db.get(BoqDocument, boq_id)
    if d is None or d.project_id != ctx.project.id:
        raise NotFoundError("BOQ not found in this project")
    return d


def _log(db, ctx, request, action, d, **details):
    audit.record(db, action, actor=ctx.auth.user, request=request, entity_type="boq_document",
                 entity_id=d.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"revision": d.revision, **details})


def _unreview(d: BoqDocument):
    d.status, d.reviewed_by_id, d.reviewed_at = "draft", None, None


@router.post("", status_code=status.HTTP_201_CREATED)
def create(body: CreateIn, request: Request, ctx: Writer, db: DB):
    rec = db.get(DesignRecord, body.design_id)
    if rec is None or rec.project_id != ctx.project.id:
        raise NotFoundError("Design not found in this project")
    _, content, meta = svc.template_items(db, body.template_version, rec.structure_type)
    d = BoqDocument(project_id=ctx.project.id, design_record_id=rec.id,
                    design_revision=rec.current_revision, template_version=meta["version"],
                    title=body.title or f"Preliminary BOQ – {rec.title}",
                    parameters=svc.check_parameters(content, body.parameters),
                    rates={k: r.model_dump() for k, r in body.rates.items()},
                    created_by_id=ctx.auth.user.id, history=[])
    db.add(d)
    db.flush()
    svc.recompute(db, d, rec, ctx.auth.user.id)
    _log(db, ctx, request, "boq.create", d, design_id=str(rec.id))
    db.commit()
    return svc.view(db, d)


@router.get("")
def list_boqs(ctx: Reader, db: DB, design_id: uuid.UUID | None = None):
    q = select(BoqDocument).where(BoqDocument.project_id == ctx.project.id)
    if design_id:
        q = q.where(BoqDocument.design_record_id == design_id)
    out = []
    for d in db.scalars(q.order_by(BoqDocument.created_at)):
        rec = db.get(DesignRecord, d.design_record_id)
        out.append({"id": str(d.id), "title": d.title, "status": d.status,
                    "revision": d.revision, "design_record_id": str(d.design_record_id),
                    "stale": rec.current_revision != d.design_revision
                    or rec.status != "concept_reviewed"})
    return out


@router.get("/{boq_id}")
def get_boq(boq_id: uuid.UUID, ctx: Reader, db: DB):
    return svc.view(db, _doc(db, ctx, boq_id))


class ParamsIn(BaseModel):
    parameters: dict[str, dict[str, Any] | None] = Field(default_factory=dict,
                                                         description="null removes")
    rates: dict[str, Rate | None] = Field(default_factory=dict)


@router.put("/{boq_id}/parameters")
def set_parameters(boq_id: uuid.UUID, body: ParamsIn, request: Request, ctx: Writer, db: DB):
    d = _doc(db, ctx, boq_id)
    rec = db.get(DesignRecord, d.design_record_id)
    _, content, _ = svc.template_items(db, d.template_version, rec.structure_type)
    params = dict(d.parameters)
    for k, p in body.parameters.items():
        if p is None:
            params.pop(k, None)
        else:
            params.update(svc.check_parameters(content, {k: p}))
    rates = dict(d.rates)
    for k, r in body.rates.items():
        if r is None:
            rates.pop(k, None)
        else:
            rates[k] = r.model_dump()
    d.parameters, d.rates = params, rates
    d.revision += 1
    _unreview(d)
    changed = svc.recompute(db, d, rec, ctx.auth.user.id)
    _log(db, ctx, request, "boq.parameters", d, changed=sorted(changed))
    db.commit()
    return svc.view(db, d)


@router.post("/{boq_id}/recalculate")
def recalculate(boq_id: uuid.UUID, request: Request, ctx: Writer, db: DB):
    """Rebuild quantities from the design's current reviewed revision."""
    d = _doc(db, ctx, boq_id)
    rec = db.get(DesignRecord, d.design_record_id)
    d.revision += 1
    _unreview(d)
    changed = svc.recompute(db, d, rec, ctx.auth.user.id)
    _log(db, ctx, request, "boq.recalculate", d, changed=sorted(changed))
    db.commit()
    return {**svc.view(db, d), "changed": changed}


class ItemEdit(BaseModel):
    quantity: float | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, min_length=5)
    notes: str | None = None
    clear_override: bool = False


@router.put("/{boq_id}/items/{code}")
def edit_item(boq_id: uuid.UUID, code: str, body: ItemEdit, request: Request, ctx: Writer,
              db: DB):
    d = _doc(db, ctx, boq_id)
    it = db.scalar(select(BoqItem).where(BoqItem.document_id == d.id, BoqItem.code == code))
    if it is None:
        raise NotFoundError("Item not found")
    if body.clear_override:
        it.override, it.quantity = None, it.computed_quantity
        it.status = "computed" if it.computed_quantity is not None else it.status
    elif body.quantity is not None:
        if not body.reason:
            raise ValidationAppError("A quantity entered by hand needs a reason")
        entry = {"quantity": body.quantity, "reason": body.reason,
                 "by": str(ctx.auth.user.id), "at": datetime.now(UTC).isoformat()}
        it.quantity = body.quantity
        if it.status in ("manual_required", "manual") or it.source == "manual":
            it.status = "manual"
            it.source = "manual" if it.source == "manual" else "manual_entry"
            it.notes = body.reason if body.notes is None else body.notes
            it.override = None
            it.flags = [x for x in it.flags if x != "quantity must be entered manually"]
            it.assumptions = [*[a for a in it.assumptions if not a.startswith("manual:")],
                              f"manual: {body.reason}"]
        else:
            it.override, it.status = entry, "manual_override"
    if body.notes is not None:
        it.notes = body.notes
    d.revision += 1
    _unreview(d)
    _log(db, ctx, request, "boq.item_edit", d, code=code)
    db.commit()
    return svc.view(db, d)


class NewItem(BaseModel):
    code: str = Field(min_length=2, max_length=20)
    category: str
    description: str = Field(min_length=3, max_length=400)
    unit: str = Field(min_length=1, max_length=30)
    quantity: float = Field(ge=0)
    basis: str = Field(min_length=5, description="How the quantity was determined")


@router.post("/{boq_id}/items", status_code=status.HTTP_201_CREATED)
def add_item(boq_id: uuid.UUID, body: NewItem, request: Request, ctx: Writer, db: DB):
    d = _doc(db, ctx, boq_id)
    rec = db.get(DesignRecord, d.design_record_id)
    _, content, _ = svc.template_items(db, d.template_version, rec.structure_type)
    if body.category not in content["categories"]:
        raise ValidationAppError("Unknown category", details={"categories":
                                                                content["categories"]})
    if db.scalar(select(BoqItem).where(BoqItem.document_id == d.id, BoqItem.code == body.code)):
        raise ValidationAppError("Item code already used")
    db.add(BoqItem(document_id=d.id, code=body.code, category=body.category,
                   description=body.description, unit=body.unit, quantity=body.quantity,
                   status="manual", source="manual", assumptions=[f"manual: {body.basis}"],
                   flags=[], inputs_used={}, missing=[], position=1000))
    d.revision += 1
    _unreview(d)
    _log(db, ctx, request, "boq.item_add", d, code=body.code)
    db.commit()
    return svc.view(db, d)


@router.delete("/{boq_id}/items/{code}")
def delete_item(boq_id: uuid.UUID, code: str, request: Request, ctx: Writer, db: DB):
    d = _doc(db, ctx, boq_id)
    it = db.scalar(select(BoqItem).where(BoqItem.document_id == d.id, BoqItem.code == code))
    if it is None or it.source != "manual":
        raise ValidationAppError("Only manually added items can be deleted")
    db.delete(it)
    d.revision += 1
    _unreview(d)
    _log(db, ctx, request, "boq.item_delete", d, code=code)
    db.commit()
    return svc.view(db, d)


@router.post("/{boq_id}/submit")
def submit(boq_id: uuid.UUID, request: Request, ctx: Writer, db: DB):
    d = _doc(db, ctx, boq_id)
    v = svc.view(db, d)
    if v["stale"]:
        raise ValidationAppError("The design changed since this BOQ; recalculate first")
    d.status = "submitted"
    _log(db, ctx, request, "boq.submit", d, flagged=v["summary"]["flagged_items"])
    db.commit()
    return svc.view(db, d)


class ReviewIn(BaseModel):
    decision: Literal["reviewed", "changes_requested"]
    notes: str = Field(min_length=5)


@router.post("/{boq_id}/review")
def review(boq_id: uuid.UUID, body: ReviewIn, request: Request, ctx: Reviewer, db: DB):
    d = _doc(db, ctx, boq_id)
    if d.status != "submitted":
        raise ValidationAppError("Only a submitted BOQ can be reviewed")
    if d.created_by_id == ctx.auth.user.id:
        raise ForbiddenError("A BOQ must be reviewed by someone other than its author")
    d.status = body.decision
    d.reviewed_by_id, d.reviewed_at = ctx.auth.user.id, datetime.now(UTC)
    d.review_notes = body.notes
    _log(db, ctx, request, "boq.review", d, decision=body.decision)
    db.commit()
    return svc.view(db, d)


@router.get("/{boq_id}/export.{fmt}")
def export(boq_id: uuid.UUID, fmt: Literal["csv", "xlsx", "pdf"], ctx: Reader, db: DB):
    v = svc.view(db, _doc(db, ctx, boq_id))
    data, mt = {"csv": (svc.to_csv, "text/csv"),
                "xlsx": (svc.to_xlsx, "application/vnd.openxmlformats-officedocument."
                                      "spreadsheetml.sheet"),
                "pdf": (svc.to_pdf, "application/pdf")}[fmt]
    name = f"boq_{boq_id.hex[:8]}_r{v['revision']}.{fmt}"
    return Response(data(v), media_type=mt,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
