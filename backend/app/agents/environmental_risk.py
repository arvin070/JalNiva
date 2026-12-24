"""M16 Environmental Risk Agent: reports screening results; never grants clearance."""

import uuid

from sqlalchemy import select

from app.agents.base import Agent, AgentContext
from app.core.exceptions import NotFoundError
from app.models.hydro import AnalysisResult

agent = Agent(
    name="environmental_risk",
    purpose="Summarise environmental screening, required reviews and affected areas.",
    guardrails=["Environmental clearance is never issued or implied by this agent.",
                "Missing layers are reported as not screened, not as clear."],
)


def _result(ctx: AgentContext, result_id: str | None) -> AnalysisResult:
    q = select(AnalysisResult).where(AnalysisResult.project_id == ctx.project_id,
                                     AnalysisResult.kind == "environmental_screening")
    if result_id:
        q = q.where(AnalysisResult.id == uuid.UUID(result_id))
    r = ctx.db.scalar(q.order_by(AnalysisResult.created_at.desc()))
    if r is None:
        raise NotFoundError("No environmental screening result; run /environment/screen first")
    return r


def _cand(r, candidate_id):
    c = r.result["candidates"].get(candidate_id)
    if c is None:
        raise NotFoundError("Candidate not in this screening")
    return c


@agent.tool("summarize_candidate", "Environmental screening summary for one candidate.",
            {"type": "object", "required": ["candidate_id"],
             "properties": {"candidate_id": {"type": "string"},
                            "screening_result_id": {"type": "string"}}})
def summarize_candidate(ctx, candidate_id: str, screening_result_id: str | None = None):
    r = _result(ctx, screening_result_id)
    c = _cand(r, candidate_id)
    return {"answer": c["summary"], "risk_score": c["risk_score"], "blocking": c["blocking"],
            "affected_area_m2": c["affected_area_m2"], "clearance_issued": False,
            "citations": [{"result_id": str(r.id)}, *[
                {"dataset_version_id": i["source_dataset_version_id"]}
                for i in c["intersections"] if i["source_dataset_version_id"]]]}


@agent.tool("required_reviews", "Reviews and authorities a candidate (or all) must go to.",
            {"type": "object", "properties": {"candidate_id": {"type": "string"},
                                              "screening_result_id": {"type": "string"}}})
def required_reviews(ctx, candidate_id: str | None = None,
                     screening_result_id: str | None = None):
    r = _result(ctx, screening_result_id)
    items = {candidate_id: _cand(r, candidate_id)} if candidate_id else r.result["candidates"]
    return {"answer": {cid: {"candidate_code": c["candidate_code"],
                             "flags": c["required_review_flags"]} for cid, c in items.items()},
            "disclaimer": r.result["disclaimer"], "citations": [{"result_id": str(r.id)}]}


@agent.tool("highest_risk", "Candidates ordered by environmental screening risk.",
            {"type": "object", "properties": {"limit": {"type": "integer"},
                                              "screening_result_id": {"type": "string"}}})
def highest_risk(ctx, limit: int = 5, screening_result_id: str | None = None):
    r = _result(ctx, screening_result_id)
    rows = sorted(r.result["candidates"].items(),
                  key=lambda kv: (-kv[1]["risk_score"], kv[1]["candidate_code"] or ""))[:limit]
    return {"answer": [{"candidate_id": k, "candidate_code": v["candidate_code"],
                        "risk_score": v["risk_score"], "blocking": v["blocking"]}
                       for k, v in rows], "citations": [{"result_id": str(r.id)}]}
