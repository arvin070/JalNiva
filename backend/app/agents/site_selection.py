"""M14 Site Selection Agent: answers questions about ranked candidates with citations."""

import uuid
from typing import Any

from sqlalchemy import select

from app.agents.base import Agent, AgentContext
from app.core.exceptions import NotFoundError
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult

agent = Agent(
    name="site_selection",
    purpose="Explain candidate rankings, evidence gaps and the field checks they need.",
    guardrails=["Rankings are screening outputs, not approved designs or decisions.",
                "Only stored results are reported; nothing is inferred beyond them."],
)


def _ranking(ctx: AgentContext, result_id: str | None) -> AnalysisResult:
    q = select(AnalysisResult).where(AnalysisResult.project_id == ctx.project_id,
                                     AnalysisResult.kind == "site_ranking")
    if result_id:
        q = q.where(AnalysisResult.id == uuid.UUID(result_id))
    r = ctx.db.scalar(q.order_by(AnalysisResult.created_at.desc()))
    if r is None:
        raise NotFoundError("No site ranking result; run /ranking first")
    return r


def _item(r: AnalysisResult, candidate_id: str) -> dict[str, Any]:
    for x in r.result["ranking"] + r.result["not_ranked"]:
        if x["candidate_id"] == candidate_id:
            return x
    raise NotFoundError("Candidate not in this ranking")


@agent.tool("top_candidates", "Best-ranked candidates, optionally of one structure type.",
            {"type": "object", "properties": {"limit": {"type": "integer"},
                                              "structure_type": {"type": "string"},
                                              "ranking_result_id": {"type": "string"}}})
def top_candidates(ctx, limit: int = 5, structure_type: str | None = None,
                   ranking_result_id: str | None = None):
    r = _ranking(ctx, ranking_result_id)
    rows = [x for x in r.result["ranking"]
            if structure_type is None or x["structure_type"] == structure_type][:limit]
    return {"answer": [{k: x[k] for k in ("rank", "candidate_code", "structure_type", "score",
                                          "evidence_completeness", "uncertainty")} for x in rows],
            "basis": r.result["basis"], "citations": [{"result_id": str(r.id)}]}


@agent.tool("explain_candidate", "Why a candidate is ranked (or not) where it is.",
            {"type": "object", "required": ["candidate_id"],
             "properties": {"candidate_id": {"type": "string"},
                            "ranking_result_id": {"type": "string"}}})
def explain_candidate(ctx, candidate_id: str, ranking_result_id: str | None = None):
    r = _ranking(ctx, ranking_result_id)
    x = _item(r, candidate_id)
    c = ctx.db.get(CandidateSite, uuid.UUID(candidate_id))
    lines = [f"{x['candidate_code']} ({x['structure_type']}) is "
             + (f"ranked {x['rank']} with score {x['score']}." if x["rank"] else
                "not ranked: " + "; ".join(x["rejection_reasons"]) + ".")]
    lines.append(f"Evidence completeness {x['evidence_completeness']:.0%}, "
                 f"uncertainty {x['uncertainty']['class']}.")
    for e in x.get("explanation", [])[:3]:
        lines.append("Driver: " + ", ".join(f"{k}={v}" for k, v in e.items()))
    return {"answer": " ".join(lines), "details": x,
            "flags": c.flags if c else [], "citations": [{"result_id": str(r.id)},
                                                         *[{"result_id": v} for v in
                                                           x["sources"].values() if v]]}


@agent.tool("field_checks", "Recommended field investigations for a candidate.",
            {"type": "object", "required": ["candidate_id"],
             "properties": {"candidate_id": {"type": "string"},
                            "ranking_result_id": {"type": "string"}}})
def field_checks(ctx, candidate_id: str, ranking_result_id: str | None = None):
    r = _ranking(ctx, ranking_result_id)
    x = _item(r, candidate_id)
    return {"answer": x["recommended_field_checks"], "citations": [{"result_id": str(r.id)}]}


@agent.tool("compare_candidates", "Side-by-side scores, completeness and reasons.",
            {"type": "object", "required": ["candidate_ids"],
             "properties": {"candidate_ids": {"type": "array", "items": {"type": "string"}},
                            "ranking_result_id": {"type": "string"}}})
def compare_candidates(ctx, candidate_ids: list[str], ranking_result_id: str | None = None):
    r = _ranking(ctx, ranking_result_id)
    rows = [_item(r, cid) for cid in candidate_ids]
    return {"answer": [{k: x.get(k) for k in ("candidate_code", "rank", "score",
                                              "evidence_completeness", "rejection_reasons")}
                       for x in rows], "citations": [{"result_id": str(r.id)}]}
