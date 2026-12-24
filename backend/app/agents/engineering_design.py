"""M20 Engineering Design Agent: explains templates, completeness, derived quantities and
alternatives. It never proposes dimensions or judges structural safety."""

import uuid

from sqlalchemy import select

from app.agents.base import Agent, AgentContext
from app.core.exceptions import NotFoundError
from app.models.design import DesignRecord, DesignRevision
from app.services import rulesets

agent = Agent(
    name="engineering_design",
    purpose="Report on conceptual design records: required inputs, completeness, "
            "geometric quantities, alternatives and review status.",
    guardrails=["Conceptual only — not for construction.",
                "Never proposes or changes dimensions; all dimensions are engineer inputs.",
                "Does not assess or certify structural safety or stability.",
                "Engineering calculations are reported only from an engineer-approved "
                "template version."],
)


def _record(ctx: AgentContext, design_id: str) -> tuple[DesignRecord, DesignRevision]:
    r = ctx.db.get(DesignRecord, uuid.UUID(design_id))
    if r is None or r.project_id != ctx.project_id:
        raise NotFoundError("Design record not found in this project")
    rev = ctx.db.scalar(select(DesignRevision).where(
        DesignRevision.record_id == r.id, DesignRevision.revision == r.current_revision))
    return r, rev


DID = {"type": "object", "required": ["design_id"],
       "properties": {"design_id": {"type": "string"}}}


@agent.tool("template_fields", "Input fields a template needs, grouped.",
            {"type": "object", "required": ["structure_type"],
             "properties": {"structure_type": {"type": "string"},
                            "version": {"type": "string"}}})
def template_fields(ctx, structure_type: str, version: str | None = None):
    content, meta = rulesets.resolve(ctx.db, "design_template", version)
    t = content["templates"].get(structure_type)
    if t is None:
        raise NotFoundError(f"No conceptual template for {structure_type}")
    groups: dict[str, list] = {}
    for f in t["fields"]:
        groups.setdefault(f["group"], []).append(
            {k: f[k] for k in ("id", "dimension", "required") if k in f})
    return {"answer": groups, "template_status": meta["status"],
            "citations": [{"rule_set": "design_template", "version": meta["version"]}]}


@agent.tool("completeness_report", "Missing and unverified inputs of a design.", DID)
def completeness_report(ctx, design_id: str):
    r, rev = _record(ctx, design_id)
    return {"answer": {**rev.completeness, "consistency_errors": rev.consistency_errors,
                       "status": r.status},
            "citations": [{"design_id": str(r.id), "revision": rev.revision}]}


@agent.tool("derived_quantities", "Quantities computed by documented methods.", DID)
def derived_quantities(ctx, design_id: str):
    r, rev = _record(ctx, design_id)
    return {"answer": rev.derived, "citations": [{"design_id": str(r.id),
                                                  "revision": rev.revision}]}


@agent.tool("compare_alternatives", "Inputs and quantities across alternative designs.", DID)
def compare_alternatives(ctx, design_id: str):
    r, _ = _record(ctx, design_id)
    out = []
    for alt in ctx.db.scalars(select(DesignRecord).where(
            DesignRecord.alternative_group == r.alternative_group)
            .order_by(DesignRecord.created_at)):
        _, rev = _record(ctx, str(alt.id))
        out.append({"design_id": str(alt.id), "title": alt.title, "status": alt.status,
                    "material": (rev.inputs.get("material_option") or {}).get("value"),
                    "quantities": {k: v.get("value") for k, v in rev.derived.items()
                                   if v.get("status") == "computed"}})
    return {"answer": out, "citations": [{"alternative_group": str(r.alternative_group)}]}


@agent.tool("review_status", "Review state and history of a design.", DID)
def review_status(ctx, design_id: str):
    r, rev = _record(ctx, design_id)
    return {"answer": {"status": r.status, "revision": r.current_revision,
                       "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
                       "review_notes": r.review_notes,
                       "meaning": "concept_reviewed means an engineer reviewed the concept; it "
                                  "is not a construction approval or safety certificate."},
            "citations": [{"design_id": str(r.id), "revision": rev.revision}]}
