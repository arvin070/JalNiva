"""M30 Documentation Agent: finds documents, checks packages and letters for missing
information, and suggests annexures — from stored records only.

It never writes a letter's facts itself, never signs, seals, authorises or sends a letter,
and never claims an approval that is not recorded."""

import uuid

from app.agents.base import Agent, AgentContext
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.documents import service as dsvc
from app.letters import service as lsvc
from app.models.documents import Letter

agent = Agent(
    name="documentation",
    purpose="Help prepare official correspondence and document packages: search the "
            "project documents, list what a letter or package is missing, and suggest "
            "annexures from uploaded documents.",
    guardrails=["Uses only verified or recorded project data; missing facts are reported, "
                "never invented.",
                "Never signs, seals, authorises or sends a letter; a human reviewer and an "
                "authorised officer must act.",
                "Never states that an approval, sanction or NOC exists unless it is "
                "recorded in the project.",
                "Respects document access levels of the requesting user."],
)


def _letter(ctx: AgentContext, letter_id: str) -> Letter:
    x = ctx.db.get(Letter, uuid.UUID(letter_id))
    if x is None or x.project_id != ctx.project_id:
        raise NotFoundError("Letter not found in this project")
    return x


def _role(ctx: AgentContext):
    return getattr(ctx, "role", None)


@agent.tool("letter_missing_information", "Fields missing or to verify in a draft, with "
            "where each value came from.",
            {"type": "object", "required": ["letter_id"],
             "properties": {"letter_id": {"type": "string"}}})
def letter_missing_information(ctx, letter_id: str):
    x = _letter(ctx, letter_id)
    c = x.content
    detail = {k: x.fields.get(k, {}).get("source") for k in
              c.get("missing_fields", []) + c.get("unverified_fields", [])}
    return {"answer": {"status": x.status, "missing": c.get("missing_fields", []),
                       "to_verify": c.get("unverified_fields", []),
                       "why": detail, "missing_annexures": c.get("missing_annexures", []),
                       "can_be_reviewed": not c.get("missing_fields")},
            "citations": [{"letter": str(x.id), "revision": x.revision}]}


@agent.tool("suggest_annexures", "Uploaded documents that fit a letter type, and the "
            "types still missing.",
            {"type": "object", "required": ["letter_type"],
             "properties": {"letter_type": {"type": "string"},
                            "candidate_id": {"type": "string"}}})
def suggest_annexures(ctx, letter_type: str, candidate_id: str | None = None):
    content, _ = lsvc.templates(ctx.db)
    t = content["types"].get(letter_type)
    if t is None:
        raise ValidationAppError("Unknown letter type")
    docs = dsvc.readable(ctx.db, ctx.project_id, _role(ctx))
    org, _ = dsvc.rules(ctx.db)
    out, missing = [], []
    for dt in t["annexures"]:
        hits = [d for d in docs if d.doc_type == dt and (
            candidate_id is None or d.candidate_site_id in (None, uuid.UUID(candidate_id)))]
        if not hits:
            missing.append(dt)
        out += [{"doc_type": dt, **r} for r in dsvc.index_rows(ctx.db, org, hits)]
    return {"answer": {"suggested": out, "missing_types": missing},
            "citations": [{"document": r["id"], "sha256": r["sha256"]} for r in out]}


@agent.tool("search_documents", "Full-text search over readable project documents.",
            {"type": "object", "required": ["query"],
             "properties": {"query": {"type": "string", "minLength": 2}}})
def search_documents(ctx, query: str):
    res = dsvc.search(ctx.db, ctx.project_id, _role(ctx), query)
    return {"answer": res, "citations": [{"document": r["id"], "version": r["version"]}
                                         for r in res]}


@agent.tool("package_status", "Whether an officer package has all required documents.",
            {"type": "object", "required": ["package_id"],
             "properties": {"package_id": {"type": "string"}}})
def package_status(ctx, package_id: str):
    rep = dsvc.package(ctx.db, ctx.project_id, _role(ctx), package_id)
    return {"answer": {"package": rep["package"]["name"],
                       "officer": rep["package"]["officer_designation"],
                       "complete": rep["complete"], "missing": rep["missing_required"],
                       "permission_records_without_file":
                           rep["permission_records_without_file"],
                       "included": [i["title"] for i in rep["items"]]},
            "citations": [{"document": i["id"], "sha256": i["sha256"]} for i in rep["items"]]}


@agent.tool("letter_status", "Workflow state of a letter and who acted.",
            {"type": "object", "required": ["letter_id"],
             "properties": {"letter_id": {"type": "string"}}})
def letter_status(ctx, letter_id: str):
    x = _letter(ctx, letter_id)
    nxt = {"draft": "submit for review", "changes_requested": "edit and resubmit",
           "in_review": "review by someone other than the drafter",
           "reviewed": "authorisation by an authorised officer",
           "authorized": "sign by hand and dispatch; then record the dispatch",
           "sent": "none"}[x.status]
    return {"answer": {"status": x.status, "next_step": nxt, "history": x.history,
                       "authorization": x.authorization, "dispatch": x.dispatch},
            "citations": [{"letter": str(x.id), "revision": x.revision}]}


@agent.tool("draft_letter", "Create a DRAFT letter from project records (never sent or "
            "authorised). Needs the letter:draft permission and an explicit request.",
            {"type": "object", "required": ["letter_type", "language"],
             "properties": {"letter_type": {"type": "string"}, "language": {"type": "string"},
                            "candidate_code": {"type": "string"}}},
            permission=Permission.LETTER_DRAFT, writes=True)
def draft_letter(ctx, letter_type: str, language: str, candidate_code: str | None = None):
    from app.agents.geospatial import site_by_code
    from app.api.v1.endpoints import letters as lep  # endpoint helpers compose the letter
    if ctx.project_ctx is None:
        raise ValidationAppError("Letters can only be drafted from an interactive request")
    content, meta = lsvc.templates(ctx.db, None)
    t = content["types"].get(letter_type)
    if t is None:
        raise ValidationAppError(f"Unknown letter type {letter_type}")
    c = site_by_code(ctx, candidate_code) if candidate_code else None
    if c is None and not t.get("site_optional"):
        raise ValidationAppError("This letter type needs a site: name a site code")
    x = Letter(project_id=ctx.project_id, letter_type=letter_type, language=language,
               template_version=meta["version"], candidate_site_id=c.id if c else None,
               title=f"{t['name']['en']} ({language}) — drafted by assistant",
               inputs={}, annexure_ids=[], created_by_id=ctx.user_id, history=[])
    ctx.db.add(x)
    ctx.db.flush()
    lep._compose(ctx.db, ctx.project_ctx, x)
    lep._hist(x, ctx.user_id, "drafted", via="assistant")
    return {"answer": {"letter_id": str(x.id), "title": x.title, "status": x.status,
                       "missing_fields": x.content.get("missing_fields", []),
                       "unverified_fields": x.content.get("unverified_fields", []),
                       "next": "Complete the missing fields, then submit for review. The letter "
                               "is a draft: it is not sent, signed or authorised."},
            "citations": [{"letter_id": str(x.id)}]}
