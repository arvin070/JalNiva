"""M18 Land and Legal Agent: permission checklists, missing documents, land status."""

import uuid

from sqlalchemy import select

from app.agents.base import Agent, AgentContext
from app.core.exceptions import NotFoundError
from app.models.hydro import AnalysisResult
from app.services.site_params import latest_result

agent = Agent(
    name="land_legal",
    purpose="Report potential permission requirements, document gaps and land status.",
    guardrails=["Not legal advice; requirements are potential and must be confirmed with "
                "the named department.",
                "Approval status is reported only from officer-recorded verifications.",
                "No personal information about landowners is returned."],
)


def _checklist(ctx: AgentContext, candidate_id: str) -> tuple[dict, str]:
    for r in ctx.db.scalars(select(AnalysisResult).where(
            AnalysisResult.project_id == ctx.project_id,
            AnalysisResult.kind == "permission_checklist")
            .order_by(AnalysisResult.created_at.desc()).limit(20)):
        c = r.result["candidates"].get(candidate_id)
        if c:
            return c, str(r.id)
    raise NotFoundError("No permission checklist for this candidate; run /permissions/checklist")


ARG = {"type": "object", "required": ["candidate_id"],
       "properties": {"candidate_id": {"type": "string"}}}


@agent.tool("permission_checklist", "Potential permissions for a candidate, in order.", ARG)
def permission_checklist(ctx, candidate_id: str):
    c, rid = _checklist(ctx, candidate_id)
    return {"answer": [{k: i[k] for k in ("sequence", "rule_id", "title", "department",
                                          "officer_designation", "applicability", "rule_status")}
                       | {"verification": i["verification"]["status"]} for i in c["items"]],
            "notice": c["notice"], "citations": [{"result_id": rid}]}


@agent.tool("missing_documents", "Documents not yet registered for a candidate.", ARG)
def missing_documents(ctx, candidate_id: str):
    c, rid = _checklist(ctx, candidate_id)
    return {"answer": c["missing_documents"], "citations": [{"result_id": rid}]}


@agent.tool("next_steps", "Requirements whose prerequisites are cleared but not yet verified.",
            ARG)
def next_steps(ctx, candidate_id: str):
    c, rid = _checklist(ctx, candidate_id)
    ready = [i for i in c["items"] if not i["waiting_on"] and i["verification"]["status"]
             not in ("verified_obtained", "verified_not_required")]
    return {"answer": [{"rule_id": i["rule_id"], "title": i["title"],
                        "department": i["department"],
                        "missing_documents": [d["name"] for d in i["documents"]
                                              if d["status"] == "missing"]} for i in ready],
            "undetermined": c["undetermined"], "citations": [{"result_id": rid}]}


@agent.tool("land_summary", "Land status and acquisition-risk flags (no personal data).", ARG)
def land_summary(ctx, candidate_id: str):
    land = latest_result(ctx.db, ctx.project_id, "land_analysis", uuid.UUID(candidate_id))
    if land is None:
        raise NotFoundError("No land analysis for this candidate; run /land/analyse")
    return {"answer": {"land_status": land["land_status"],
                       "land_feasibility": land["land_feasibility"],
                       "acquisition_risk_flags": land["acquisition_risk_flags"],
                       "parcels": [{k: p[k] for k in ("survey_number", "subdivision", "village",
                                                      "ownership_category", "affected_total_m2",
                                                      "ownership_verified")}
                                   for p in land["parcels"]]},
            "citations": [{"result_id": land["_result_id"]}]}


@agent.tool("sites_by_land_status", "Sites grouped by land status from the latest land "
            "analysis (private, mixed, government, unknown...).",
            {"type": "object", "properties": {}})
def sites_by_land_status(ctx):
    r = ctx.db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id == ctx.project_id, AnalysisResult.kind == "land_analysis")
        .order_by(AnalysisResult.created_at.desc()).limit(1))
    if r is None:
        raise NotFoundError("No land analysis stored (M17)")
    groups: dict[str, list] = {}
    for x in (r.result.get("candidates") or {}).values():
        cats = sorted({p.get("ownership_category") for p in x.get("parcels", [])} - {None})
        groups.setdefault(x.get("land_status") or "unknown", []).append(
            {"candidate_code": x.get("candidate_code"), "ownership_categories": cats,
             "acquisition_risk_flags": x.get("acquisition_risk_flags", [])})
    involves = {k: v for k, v in groups.items() if k in ("private", "mixed")}
    return {"answer": {"by_status": groups, "involving_private_land": involves,
                       "note": "Ownership is from the parcel layer as loaded; it is not a "
                               "title verification. 'unknown' means no parcel data covers "
                               "the site, so private land cannot be ruled out."},
            "citations": [{"result_id": str(r.id), "kind": "land_analysis"}]}


@agent.tool("permission_status", "Permission cases (M31): internal stages, official "
            "decisions on record, missing documents and bottlenecks.",
            {"type": "object", "properties": {}})
def permission_status(ctx):
    from datetime import date

    from app.permits import service as psvc
    d = psvc.dashboard(ctx.db, ctx.project_id, date.today())
    return {"answer": {"totals": d["totals"], "official_decisions": d["official_decisions"],
                       "missing_documents": d["missing_documents"],
                       "blocking_others": d["bottlenecks"]["blocking_others"],
                       "notice": d["notice"]},
            "citations": [{"permit_case_id": p["id"]} for p in d["pending_permissions"]]}
