"""M20 preliminary engineering design workspace APIs and the Engineering Design Agent."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agents import engineering_design
from app.agents.base import AgentContext
from app.api.deps import DB, Auth, Config, ProjectContext, require_project
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.design import drawings
from app.design import engine as de
from app.models.design import DesignRecord, DesignRevision
from app.models.geo import CandidateSite
from app.services import audit, rulesets

rulesets.register_validator("design_template", de.validate_templates)

router = APIRouter(tags=["engineering design"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Writer = Annotated[ProjectContext, Depends(require_project(Permission.STRUCTURE_WRITE))]
Reviewer = Annotated[ProjectContext, Depends(require_project(Permission.DESIGN_REVIEW))]
EDITABLE = ("draft", "changes_requested")
# A reviewed concept may be revised: the edit creates a new revision and returns the
# design to draft, so the change must be reviewed again (M25 BOQs follow it).
REVISABLE = (*EDITABLE, "concept_reviewed")


@router.get("/design-templates")
def templates(auth: Auth, db: DB, version: str | None = None):
    content, meta = rulesets.resolve(db, "design_template", version)
    return {"meta": meta, "templates": content["templates"], "notice": de.NOTICE,
            "units": de.UNITS, "input_sources": de.SOURCES}


def _evaluate(db, structure: str, version: str, inputs_raw: dict) -> dict[str, Any]:
    content, meta = rulesets.resolve(db, "design_template", version)
    t = content["templates"].get(structure)
    if t is None:
        raise ValidationAppError(f"No conceptual template for {structure}",
                                 details={"available": sorted(content["templates"])})
    inputs, errs = de.normalise(t, inputs_raw)
    if errs:
        raise ValidationAppError("Design inputs are invalid", details=errs)
    derived, consistency = de.calculate(structure, t, inputs, meta["status"] == "approved")
    return {"inputs": inputs, "derived": derived, "consistency_errors": consistency,
            "completeness": de.completeness(t, inputs),
            "drawing_svg": None if consistency else drawings.render(structure, inputs, derived),
            "template_status": meta["status"]}


def _raw(inputs: dict) -> dict:
    """Stored canonical inputs back to the {value, unit, source} input form."""
    out = {}
    for k, i in inputs.items():
        out[k] = {"value": i["value"], "unit": i.get("unit"), "source": i["source"]}
    return out


def _record(db, ctx, design_id) -> DesignRecord:
    r = db.get(DesignRecord, design_id)
    if r is None or r.project_id != ctx.project.id:
        raise NotFoundError("Design record not found in this project")
    return r


def _rev(db, r: DesignRecord, n: int | None = None) -> DesignRevision:
    rev = db.scalar(select(DesignRevision).where(DesignRevision.record_id == r.id,
                                                 DesignRevision.revision ==
                                                 (n or r.current_revision)))
    if rev is None:
        raise NotFoundError("Revision not found")
    return rev


def _out(r: DesignRecord, rev: DesignRevision, template_status: str | None = None) -> dict:
    return {"id": str(r.id), "title": r.title, "structure_type": r.structure_type,
            "candidate_site_id": str(r.candidate_site_id) if r.candidate_site_id else None,
            "alternative_group": str(r.alternative_group), "status": r.status,
            "template_version": r.template_version, "template_status": template_status,
            "revision": rev.revision, "inputs": rev.inputs, "derived": rev.derived,
            "completeness": rev.completeness, "consistency_errors": rev.consistency_errors,
            "has_drawing": rev.drawing_svg is not None, "change_note": rev.change_note,
            "review": {"reviewed_by_id": str(r.reviewed_by_id) if r.reviewed_by_id else None,
                       "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
                       "notes": r.review_notes},
            "notice": de.NOTICE}


class DesignIn(BaseModel):
    structure_type: str
    title: str = Field(min_length=1, max_length=200)
    candidate_site_id: uuid.UUID | None = None
    template_version: str | None = None
    alternative_of: uuid.UUID | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    change_note: str | None = None


@router.post("/projects/{project_id}/designs", status_code=status.HTTP_201_CREATED)
def create(body: DesignIn, request: Request, ctx: Writer, db: DB):
    group = uuid.uuid4()
    version = body.template_version
    if body.alternative_of:
        base = _record(db, ctx, body.alternative_of)
        if base.structure_type != body.structure_type:
            raise ValidationAppError("An alternative must be the same structure type")
        group, version = base.alternative_group, version or base.template_version
    if body.candidate_site_id:
        c = db.get(CandidateSite, body.candidate_site_id)
        if c is None or c.project_id != ctx.project.id:
            raise NotFoundError("Candidate not found in this project")
    _, meta = rulesets.resolve(db, "design_template", version)
    ev = _evaluate(db, body.structure_type, meta["version"], body.inputs)
    r = DesignRecord(project_id=ctx.project.id, candidate_site_id=body.candidate_site_id,
                     structure_type=body.structure_type, title=body.title,
                     alternative_group=group, template_version=meta["version"],
                     created_by_id=ctx.auth.user.id)
    db.add(r)
    db.flush()
    rev = DesignRevision(record_id=r.id, revision=1, inputs=ev["inputs"], derived=ev["derived"],
                         completeness=ev["completeness"],
                         consistency_errors=ev["consistency_errors"],
                         drawing_svg=ev["drawing_svg"], change_note=body.change_note,
                         created_by_id=ctx.auth.user.id)
    db.add(rev)
    audit.record(db, "design.create", actor=ctx.auth.user, request=request,
                 entity_type="design_record", entity_id=r.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"structure": r.structure_type, "template": r.template_version})
    db.commit()
    return _out(r, rev, ev["template_status"])


@router.get("/projects/{project_id}/designs")
def list_designs(ctx: Reader, db: DB, candidate_id: uuid.UUID | None = None):
    q = select(DesignRecord).where(DesignRecord.project_id == ctx.project.id)
    if candidate_id:
        q = q.where(DesignRecord.candidate_site_id == candidate_id)
    return [{"id": str(r.id), "title": r.title, "structure_type": r.structure_type,
             "status": r.status, "revision": r.current_revision,
             "alternative_group": str(r.alternative_group)}
            for r in db.scalars(q.order_by(DesignRecord.created_at))]


@router.get("/projects/{project_id}/designs/{design_id}")
def get_design(design_id: uuid.UUID, ctx: Reader, db: DB, revision: int | None = None):
    r = _record(db, ctx, design_id)
    return _out(r, _rev(db, r, revision))


class InputsUpdate(BaseModel):
    inputs: dict[str, Any] = Field(description="Fields to set; a null value removes a field")
    change_note: str = Field(min_length=3)


@router.put("/projects/{project_id}/designs/{design_id}/inputs")
def update_inputs(design_id: uuid.UUID, body: InputsUpdate, request: Request, ctx: Writer,
                  db: DB):
    r = _record(db, ctx, design_id)
    if r.status not in REVISABLE:
        raise ValidationAppError(f"A design in status '{r.status}' cannot be edited; create an "
                                 "alternative instead")
    previous_review = None
    if r.status == "concept_reviewed":
        previous_review = {"revision": r.current_revision,
                           "reviewed_by_id": str(r.reviewed_by_id),
                           "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None}
        r.reviewed_by_id, r.reviewed_at, r.review_notes = None, None, None
    cur = _rev(db, r)
    raw = _raw(cur.inputs)
    for k, v in body.inputs.items():
        if v is None:
            raw.pop(k, None)
        else:
            raw[k] = v
    ev = _evaluate(db, r.structure_type, r.template_version, raw)
    r.current_revision += 1
    r.status = "draft"
    rev = DesignRevision(record_id=r.id, revision=r.current_revision, inputs=ev["inputs"],
                         derived=ev["derived"], completeness=ev["completeness"],
                         consistency_errors=ev["consistency_errors"],
                         drawing_svg=ev["drawing_svg"], change_note=body.change_note,
                         created_by_id=ctx.auth.user.id)
    db.add(rev)
    audit.record(db, "design.revise", actor=ctx.auth.user, request=request,
                 entity_type="design_record", entity_id=r.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"revision": r.current_revision, "fields": sorted(body.inputs),
                          "superseded_review": previous_review})
    db.commit()
    return _out(r, rev, ev["template_status"])


@router.get("/projects/{project_id}/designs/{design_id}/revisions")
def revisions(design_id: uuid.UUID, ctx: Reader, db: DB):
    r = _record(db, ctx, design_id)
    revs = list(db.scalars(select(DesignRevision).where(DesignRevision.record_id == r.id)
                           .order_by(DesignRevision.revision)))
    out, prev = [], {}
    for rev in revs:
        cur = {k: v.get("value") for k, v in rev.inputs.items()}
        changed = sorted(k for k in cur.keys() | prev.keys() if cur.get(k) != prev.get(k))
        out.append({"revision": rev.revision, "created_at": rev.created_at.isoformat(),
                    "created_by_id": str(rev.created_by_id) if rev.created_by_id else None,
                    "change_note": rev.change_note, "changed_fields": changed,
                    "complete": rev.completeness["complete"]})
        prev = cur
    return out


@router.get("/projects/{project_id}/designs/{design_id}/drawing.svg")
def drawing(design_id: uuid.UUID, ctx: Reader, db: DB, revision: int | None = None):
    rev = _rev(db, _record(db, ctx, design_id), revision)
    if rev.drawing_svg is None:
        raise NotFoundError("No drawing: required dimensions are missing or inconsistent")
    return Response(rev.drawing_svg, media_type="image/svg+xml")


@router.post("/projects/{project_id}/designs/{design_id}/submit")
def submit(design_id: uuid.UUID, request: Request, ctx: Writer, db: DB):
    r = _record(db, ctx, design_id)
    if r.status not in EDITABLE:
        raise ValidationAppError(f"Cannot submit a design in status '{r.status}'")
    rev = _rev(db, r)
    blockers = []
    if not rev.completeness["complete"]:
        blockers.append({"missing_required": rev.completeness["missing_required"]})
    if rev.completeness["unverified_field_inputs"]:
        blockers.append({"survey_or_foundation_from_gis_estimate":
                         rev.completeness["unverified_field_inputs"]})
    if rev.consistency_errors:
        blockers.append({"consistency_errors": rev.consistency_errors})
    if blockers:
        raise ValidationAppError("Design is not ready for engineering review", details=blockers)
    r.status = "submitted"
    audit.record(db, "design.submit", actor=ctx.auth.user, request=request,
                 entity_type="design_record", entity_id=r.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"revision": r.current_revision})
    db.commit()
    return _out(r, rev)


class ReviewIn(BaseModel):
    decision: Literal["concept_reviewed", "changes_requested", "rejected"]
    notes: str = Field(min_length=5)


@router.post("/projects/{project_id}/designs/{design_id}/review")
def review(design_id: uuid.UUID, body: ReviewIn, request: Request, ctx: Reviewer, db: DB):
    r = _record(db, ctx, design_id)
    if r.status != "submitted":
        raise ValidationAppError("Only a submitted design can be reviewed")
    authors = set(db.scalars(select(DesignRevision.created_by_id).where(
        DesignRevision.record_id == r.id))) | {r.created_by_id}
    if ctx.auth.user.id in authors:
        raise ForbiddenError("A design must be reviewed by an engineer who did not "
                                    "author any of its revisions")
    r.status = body.decision
    r.reviewed_by_id, r.reviewed_at = ctx.auth.user.id, datetime.now(UTC)
    r.review_notes = body.notes
    recalculated = []
    if body.decision == "concept_reviewed":
        # M25: BOQs of this design follow its reviewed parameters
        from app.boq import service as boq_svc
        from app.models.boq import BoqDocument
        for doc in db.scalars(select(BoqDocument).where(BoqDocument.design_record_id == r.id)):
            if doc.design_revision != r.current_revision:
                doc.revision += 1
                doc.status, doc.reviewed_by_id, doc.reviewed_at = "draft", None, None
                boq_svc.recompute(db, doc, r, ctx.auth.user.id)
                recalculated.append(str(doc.id))
    audit.record(db, "design.review", actor=ctx.auth.user, request=request,
                 entity_type="design_record", entity_id=r.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"decision": body.decision, "revision": r.current_revision})
    db.commit()
    out = _out(r, _rev(db, r))
    out["boq_recalculated"] = recalculated
    out["review_meaning"] = ("Conceptual review only. Not a construction approval, structural "
                             "design or safety certificate.")
    return out


@router.get("/projects/{project_id}/designs/{design_id}/alternatives")
def alternatives(design_id: uuid.UUID, ctx: Reader, db: DB):
    r = _record(db, ctx, design_id)
    rows = []
    for alt in db.scalars(select(DesignRecord).where(
            DesignRecord.alternative_group == r.alternative_group,
            DesignRecord.project_id == ctx.project.id).order_by(DesignRecord.created_at)):
        rev = _rev(db, alt)
        rows.append({"id": str(alt.id), "title": alt.title, "status": alt.status,
                     "revision": rev.revision,
                     "inputs": {k: v.get("value") for k, v in rev.inputs.items()
                                if not isinstance(v.get("value"), list)},
                     "quantities": {k: v["value"] for k, v in rev.derived.items()
                                    if v.get("status") == "computed"},
                     "complete": rev.completeness["complete"]})
    keys = set().union(*(x["inputs"] for x in rows)) if rows else set()
    differs = sorted(k for k in keys if len({str(x["inputs"].get(k)) for x in rows}) > 1)
    return {"alternative_group": str(r.alternative_group), "alternatives": rows,
            "inputs_that_differ": differs, "notice": de.NOTICE}


class AgentCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/projects/{project_id}/agents/engineering-design")
def describe_agent(ctx: Reader):
    return engineering_design.agent.describe()


@router.post("/projects/{project_id}/agents/engineering-design")
def call_agent(body: AgentCall, ctx: Reader, db: DB, settings: Config):
    return engineering_design.agent.call(
        AgentContext(db, ctx.project.id, ctx.auth.user.id, settings), body.tool, body.arguments)
