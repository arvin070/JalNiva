"""M30 official letter drafts (English / Tamil), review, authorisation and dispatch record,
and the Documentation Agent."""

import io
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agents import documentation
from app.agents.base import AgentContext
from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.documents import service as dsvc
from app.letters import export as lx
from app.letters import service as svc
from app.models.documents import Letter, ProjectDocument
from app.models.geo import CandidateSite
from app.services import audit, rulesets
from app.services.ingest import store_for

rulesets.register_validator("letter_template", svc.validate_templates)

router = APIRouter(prefix="/projects/{project_id}", tags=["letters"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Drafter = Annotated[ProjectContext, Depends(require_project(Permission.LETTER_DRAFT))]
Authorizer = Annotated[ProjectContext, Depends(require_project(Permission.LETTER_AUTHORIZE))]


class LetterIn(BaseModel):
    letter_type: str
    language: Literal["en", "ta"]
    candidate_id: uuid.UUID | None = None
    title: str | None = None
    template_version: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict, description=(
        "reference_number, letter_date, sender/recipient designation and office, "
        "references[], copy_to[], budget_amount, inspection_date_requested, "
        "permission_rule_id, subject_text, message_text, requested_action_text, "
        "justification_extra; village/taluk only if the boundary layer lacks them"))
    annexure_ids: list[uuid.UUID] = Field(default_factory=list)


def _letter(db, ctx, lid) -> Letter:
    x = db.get(Letter, lid)
    if x is None or x.project_id != ctx.project.id:
        raise NotFoundError("Letter not found in this project")
    return x


def _log(db, ctx, request, action, x: Letter, **details):
    audit.record(db, action, actor=ctx.auth.user, request=request, entity_type="letter",
                 entity_id=x.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"revision": x.revision, "status": x.status, **details})


def _check_inputs(inputs: dict) -> dict:
    allowed = set(svc.INPUTS) | {"references", "copy_to", "permission_rule_id"}
    bad = sorted(set(inputs) - allowed)
    if bad:
        raise ValidationAppError(f"Unknown inputs {bad}", details={"allowed": sorted(allowed)})
    for k in ("references", "copy_to"):
        if k in inputs and not isinstance(inputs[k], list):
            raise ValidationAppError(f"{k} must be a list of strings")
    return inputs


def _compose(db, ctx, x: Letter) -> None:
    content, _ = svc.templates(db, x.template_version)
    c = db.get(CandidateSite, x.candidate_site_id) if x.candidate_site_id else None
    F = svc.resolve_fields(db, ctx.project, c, x.language, x.inputs)
    chosen, missing_annex = svc.annexure_list(db, content, ctx.project.id, ctx.role,
                                              x.annexure_ids, x.letter_type, dsvc.can_read)
    out = svc.render(content, x.letter_type, x.language, F, x.inputs, chosen)
    x.fields = F
    x.content = {**out, "annexures": chosen, "missing_annexures": missing_annex,
                 "composed_at": datetime.now(UTC).isoformat()}


def _view(x: Letter) -> dict:
    c = x.content
    return {"id": str(x.id), "letter_type": x.letter_type, "language": x.language,
            "title": x.title, "status": x.status, "revision": x.revision,
            "template_version": x.template_version,
            "candidate_site_id": str(x.candidate_site_id) if x.candidate_site_id else None,
            "inputs": x.inputs, "fields": x.fields, "content": c,
            "missing_information": {"fields": c.get("missing_fields", []),
                                    "to_verify": c.get("unverified_fields", []),
                                    "annexures": c.get("missing_annexures", [])},
            "ready_for_authorisation": not c.get("missing_fields"),
            "review": {"by": str(x.reviewed_by_id) if x.reviewed_by_id else None,
                       "at": x.reviewed_at.isoformat() if x.reviewed_at else None,
                       "notes": x.review_notes},
            "authorization": x.authorization, "dispatch": x.dispatch,
            "document_id": str(x.document_id) if x.document_id else None,
            "history": x.history,
            "notice": "Draft generated from project records. The system does not sign, "
                      "seal or send letters, and does not state approvals that are not "
                      "recorded."}


def _hist(x: Letter, user_id, action: str, **kw):
    x.history = [*x.history, {"at": datetime.now(UTC).isoformat(), "by": str(user_id),
                              "action": action, "revision": x.revision, **kw}]


@router.get("/letters/templates")
def list_templates(ctx: Reader, db: DB):
    content, meta = svc.templates(db)
    return {"template": meta, "review": content["review"],
            "types": {k: {"name": v["name"], "annexures": v["annexures"]}
                      for k, v in content["types"].items()},
            "languages": list(svc.LANGS)}


@router.post("/letters", status_code=status.HTTP_201_CREATED)
def create_letter(body: LetterIn, request: Request, ctx: Drafter, db: DB):
    content, meta = svc.templates(db, body.template_version)
    t = content["types"].get(body.letter_type)
    if t is None:
        raise ValidationAppError("Unknown letter type", details={"types": list(content["types"])})
    if body.candidate_id is None and not t.get("site_optional"):
        raise ValidationAppError("This letter type needs candidate_id (the site)")
    if body.candidate_id:
        c = db.get(CandidateSite, body.candidate_id)
        if c is None or c.project_id != ctx.project.id:
            raise ValidationAppError("Candidate not in this project")
    x = Letter(project_id=ctx.project.id, letter_type=body.letter_type, language=body.language,
               template_version=meta["version"], candidate_site_id=body.candidate_id,
               title=body.title or f"{t['name']['en']} ({body.language})",
               inputs=_check_inputs(body.inputs),
               annexure_ids=[str(i) for i in body.annexure_ids],
               created_by_id=ctx.auth.user.id, history=[])
    db.add(x)
    db.flush()
    _compose(db, ctx, x)
    _hist(x, ctx.auth.user.id, "drafted")
    _log(db, ctx, request, "letters.create", x, missing=x.content["missing_fields"])
    db.commit()
    return _view(x)


@router.get("/letters")
def list_letters(ctx: Reader, db: DB):
    return [{"id": str(x.id), "title": x.title, "letter_type": x.letter_type,
             "language": x.language, "status": x.status, "revision": x.revision,
             "missing_fields": len(x.content.get("missing_fields", []))}
            for x in db.scalars(select(Letter).where(Letter.project_id == ctx.project.id)
                                .order_by(Letter.created_at))]


@router.get("/letters/{letter_id}")
def get_letter(letter_id: uuid.UUID, ctx: Reader, db: DB):
    return _view(_letter(db, ctx, letter_id))


class LetterEdit(BaseModel):
    inputs: dict[str, Any | None] = Field(default_factory=dict, description="null removes")
    annexure_ids: list[uuid.UUID] | None = None
    title: str | None = None


def _editable(x: Letter):
    if x.status in ("authorized", "sent"):
        raise ValidationAppError(f"A {x.status} letter cannot be changed; draft a new one")


@router.put("/letters/{letter_id}")
def edit_letter(letter_id: uuid.UUID, body: LetterEdit, request: Request, ctx: Drafter, db: DB):
    x = _letter(db, ctx, letter_id)
    _editable(x)
    inputs = dict(x.inputs)
    for k, v in body.inputs.items():
        if v is None:
            inputs.pop(k, None)
        else:
            inputs[k] = v
    x.inputs = _check_inputs(inputs)
    if body.annexure_ids is not None:
        x.annexure_ids = [str(i) for i in body.annexure_ids]
    if body.title:
        x.title = body.title
    x.revision += 1
    x.status, x.reviewed_by_id, x.reviewed_at = "draft", None, None
    _compose(db, ctx, x)
    x.updated_at = datetime.now(UTC)
    _hist(x, ctx.auth.user.id, "edited", inputs=sorted(body.inputs))
    _log(db, ctx, request, "letters.edit", x)
    db.commit()
    return _view(x)


@router.post("/letters/{letter_id}/refresh")
def refresh(letter_id: uuid.UUID, request: Request, ctx: Drafter, db: DB):
    """Re-read the project records (e.g. after a sanction was recorded)."""
    x = _letter(db, ctx, letter_id)
    _editable(x)
    def strip(c):
        return {k: v for k, v in c.items() if k != "composed_at"}
    before = strip(x.content)
    _compose(db, ctx, x)
    if strip(x.content) != before:
        x.revision += 1
        x.status, x.reviewed_by_id, x.reviewed_at = "draft", None, None
    _hist(x, ctx.auth.user.id, "refreshed from records")
    _log(db, ctx, request, "letters.refresh", x)
    db.commit()
    return _view(x)


@router.post("/letters/{letter_id}/submit")
def submit(letter_id: uuid.UUID, request: Request, ctx: Drafter, db: DB):
    x = _letter(db, ctx, letter_id)
    if x.status not in ("draft", "changes_requested"):
        raise ValidationAppError(f"Cannot submit a {x.status} letter")
    x.status = "in_review"
    _hist(x, ctx.auth.user.id, "submitted for review")
    _log(db, ctx, request, "letters.submit", x)
    db.commit()
    return _view(x)


class ReviewIn(BaseModel):
    decision: Literal["reviewed", "changes_requested"]
    notes: str = Field(min_length=5)
    acknowledge_unverified: bool = False


@router.post("/letters/{letter_id}/review")
def review(letter_id: uuid.UUID, body: ReviewIn, request: Request, ctx: Drafter, db: DB):
    x = _letter(db, ctx, letter_id)
    if x.status != "in_review":
        raise ValidationAppError("Only a letter in review can be reviewed")
    if x.created_by_id == ctx.auth.user.id:
        raise ForbiddenError("A letter must be reviewed by someone other than its drafter")
    if body.decision == "reviewed":
        if x.content.get("missing_fields"):
            raise ValidationAppError("Missing information must be completed first",
                                     details={"missing": x.content["missing_fields"]})
        if x.content.get("unverified_fields") and not body.acknowledge_unverified:
            raise ValidationAppError("Values marked TO VERIFY must be acknowledged by the "
                                     "reviewer", details={"to_verify":
                                                          x.content["unverified_fields"]})
    x.status = body.decision
    x.reviewed_by_id, x.reviewed_at, x.review_notes = ctx.auth.user.id, datetime.now(UTC), \
        body.notes
    _hist(x, ctx.auth.user.id, f"review: {body.decision}", notes=body.notes,
          acknowledged_unverified=x.content.get("unverified_fields") if
          body.acknowledge_unverified else [])
    _log(db, ctx, request, "letters.review", x, decision=body.decision)
    db.commit()
    return _view(x)


class AuthorizeIn(BaseModel):
    officer_designation: str = Field(min_length=3)
    authorization_reference: str | None = None
    notes: str | None = None


@router.post("/letters/{letter_id}/authorize")
def authorize(letter_id: uuid.UUID, body: AuthorizeIn, request: Request, ctx: Authorizer,
              db: DB):
    """Records that an authorised officer approved this reviewed text for dispatch. The
    letter must still be signed by hand (or by the office's own signing process)."""
    x = _letter(db, ctx, letter_id)
    if x.status != "reviewed":
        raise ValidationAppError("Only a reviewed letter can be authorised")
    if x.created_by_id == ctx.auth.user.id:
        raise ForbiddenError("The drafter cannot authorise their own letter")
    x.status, x.authorized_by_id, x.authorized_at = "authorized", ctx.auth.user.id, \
        datetime.now(UTC)
    x.authorization = {**body.model_dump(), "revision": x.revision,
                       "at": x.authorized_at.isoformat(),
                       "statement": "Authorised for dispatch; signature and seal to be "
                                    "applied by the officer, not by the system."}
    _hist(x, ctx.auth.user.id, "authorised", designation=body.officer_designation)
    _log(db, ctx, request, "letters.authorize", x)
    db.commit()
    return _view(x)


class DispatchIn(BaseModel):
    dispatch_number: str = Field(min_length=1)
    dispatch_date: date
    mode: Literal["post", "hand_delivery", "email", "e_office", "other"]
    notes: str | None = None


@router.post("/letters/{letter_id}/dispatch")
def dispatch(letter_id: uuid.UUID, body: DispatchIn, request: Request, ctx: Drafter, db: DB,
             settings: Config):
    """Record that the signed letter was sent by the office. The authorised (unsigned)
    text is filed in '10 Official Correspondence'."""
    x = _letter(db, ctx, letter_id)
    if x.status != "authorized":
        raise ValidationAppError("Only an authorised letter can be recorded as sent")
    view = _view(x)
    view["status"] = "sent"
    data = lx.to_pdf(view)
    content, _ = dsvc.rules(db)
    dsvc.ensure_folders(db, ctx.project.id)
    d = ProjectDocument(project_id=ctx.project.id, folder_code="10", doc_type="correspondence",
                        title=f"{x.title} — dispatch {body.dispatch_number} (unsigned text)",
                        candidate_site_id=x.candidate_site_id, access_level="project",
                        created_by_id=ctx.auth.user.id, tags=["letter", x.letter_type],
                        classification={"method": "generated letter", "confidence": "high",
                                        "doc_type": "correspondence", "folder": "10"},
                        history=[{"at": datetime.now(UTC).isoformat(),
                                  "by": str(ctx.auth.user.id),
                                  "action": f"filed from letter {x.id}"}])
    db.add(d)
    db.flush()
    dsvc.store_version(db, store_for(settings), d, io.BytesIO(data),
                       f"letter_{x.id.hex[:8]}_r{x.revision}.pdf",
                       settings.max_upload_mb * 1024 * 1024, ctx.auth.user.id,
                       "authorised letter text; the signed copy is held by the office", None)
    x.status, x.document_id = "sent", d.id
    x.dispatch = {**body.model_dump(mode="json"), "recorded_by": str(ctx.auth.user.id)}
    _hist(x, ctx.auth.user.id, "dispatch recorded", number=body.dispatch_number)
    _log(db, ctx, request, "letters.dispatch", x, document_id=str(d.id))
    db.commit()
    return _view(x)


@router.get("/letters/{letter_id}/export.{fmt}")
def export(letter_id: uuid.UUID, fmt: Literal["docx", "pdf"], request: Request, ctx: Reader,
           db: DB):
    x = _letter(db, ctx, letter_id)
    v = _view(x)
    data, mt = (lx.to_docx(v), "application/vnd.openxmlformats-officedocument."
                               "wordprocessingml.document") if fmt == "docx" else \
        (lx.to_pdf(v), "application/pdf")
    _log(db, ctx, request, "letters.export", x, format=fmt)
    db.commit()
    tag = "draft" if x.status not in ("authorized", "sent") else "unsigned"
    return Response(data, media_type=mt, headers={
        "Content-Disposition": f'attachment; filename="letter_{x.id.hex[:8]}_r{x.revision}_'
                               f'{tag}.{fmt}"'})


class AgentCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/agents/documentation")
def describe_agent(ctx: Reader):
    return documentation.agent.describe()


@router.post("/agents/documentation")
def call_agent(body: AgentCall, ctx: Reader, db: DB, settings: Config):
    ctx_ = AgentContext(db, ctx.project.id, ctx.auth.user.id, settings)
    ctx_.role = ctx.role  # type: ignore[attr-defined]
    return documentation.agent.call(ctx_, body.tool, body.arguments)
