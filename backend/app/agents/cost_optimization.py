"""M27 Cost Optimization Agent: explains stored portfolio runs and answers budget what-ifs.

It reads stored M27 runs and, for what-ifs, re-runs the same deterministic optimiser on the
officer's stored inputs without saving anything. It never allocates or sanctions funds,
never invents a cost, benefit or beneficiary figure, and never ranks a site that the
screening excluded.
"""

import uuid

from sqlalchemy import select

from app.agents.base import Agent, AgentContext
from app.core.exceptions import NotFoundError
from app.models.hydro import AnalysisResult
from app.models.project import Project
from app.portfolio import service as svc

agent = Agent(
    name="cost_optimization",
    purpose="Explain budget-constrained portfolios of water-conservation works: what was "
            "selected or rejected and why, how shared runoff was handled, and how the "
            "result changes with the budget.",
    guardrails=["Decision support only: does not allocate, sanction or approve funds.",
                "Uses only stored M21 benefits, M26 cost estimates and officer-supplied "
                "beneficiary figures; never invents a cost, benefit or rate.",
                "Excluded alternatives stay excluded; their reasons are reported.",
                "Does not certify engineering safety or feasibility."],
)

RUN = {"type": "object", "properties": {"run_id": {"type": "string"}}}


def _run(ctx: AgentContext, run_id: str | None) -> AnalysisResult:
    q = select(AnalysisResult).where(AnalysisResult.project_id == ctx.project_id,
                                     AnalysisResult.kind == svc.KIND)
    if run_id:
        q = q.where(AnalysisResult.id == uuid.UUID(run_id))
    r = ctx.db.scalar(q.order_by(AnalysisResult.created_at.desc()).limit(1))
    if r is None:
        raise NotFoundError("No portfolio optimisation run; run /portfolio/optimize first")
    return r


def _cite(r: AnalysisResult) -> list[dict]:
    return [{"portfolio_run": str(r.id), "created_at": r.created_at.isoformat()}]


FIELDS = ("sites", "total_cost", "remaining_budget", "water_conserved_m3",
          "shared_runoff_deduction_m3", "lifecycle_cost_pv", "lifecycle_cost_per_m3",
          "households_covered", "priority_villages_missed", "mean_readiness")


@agent.tool("compare_portfolios", "Headline figures of the three portfolios of a run.", RUN)
def compare_portfolios(ctx, run_id: str | None = None):
    r = _run(ctx, run_id)
    res = r.result
    out = {name: ({k: p.get(k) for k in FIELDS} | {"selected": [x["label"] for x in
                                                               p.get("selected", [])]}
                  if p.get("status") == "solved" else {"status": p.get("status"),
                                                        "reasons": p.get("reasons")})
           for name, p in res.get("portfolios", {}).items()}
    return {"answer": {"label": res["label"], "budget": res["budget"], "portfolios": out,
                       "infeasible": res.get("infeasible")}, "citations": _cite(r)}


@agent.tool("explain_alternative", "Why one design was funded, rejected or excluded.",
            {"type": "object", "required": ["design_id"],
             "properties": {"design_id": {"type": "string"}, "run_id": {"type": "string"}}})
def explain_alternative(ctx, design_id: str, run_id: str | None = None):
    r = _run(ctx, run_id)
    res = r.result
    alt = next((a for a in res["alternatives"] if a["id"] == design_id), None)
    if alt is None:
        raise NotFoundError("Design not in this run")
    per = {}
    for name, p in res.get("portfolios", {}).items():
        for k in ("selected", "rejected"):
            hit = next((x for x in p.get("decisions", {}).get(k, []) if x["id"] == design_id),
                       None)
            if hit:
                per[name] = {"decision": k, "reasons": hit["reasons"]}
    keys = ("label", "eligible", "excluded_because", "benefit_m3", "runoff_cap_m3", "cost",
            "lifecycle_pv", "cost_per_m3", "land", "env_risk", "readiness",
            "readiness_components", "villages", "flags", "sources")
    return {"answer": {**{k: alt.get(k) for k in keys}, "portfolios": per},
            "citations": _cite(r) + [{"source": k, "id": v}
                                     for k, v in (alt.get("sources") or {}).items()]}


@agent.tool("shared_runoff", "Sites that share catchment runoff and where it limited the "
            "portfolio.", RUN)
def shared_runoff(ctx, run_id: str | None = None):
    r = _run(ctx, run_id)
    res = r.result
    return {"answer": {"connected_sites": res.get("shared_catchments", []),
                       "binding": {n: p.get("binding_runoff_constraints")
                                   for n, p in res.get("portfolios", {}).items()
                                   if p.get("status") == "solved"},
                       "deduction_m3": {n: p.get("shared_runoff_deduction_m3")
                                        for n, p in res.get("portfolios", {}).items()
                                        if p.get("status") == "solved"}},
            "citations": _cite(r) + [{"m22_scenario_run": res["inputs"]
                                      ["scenario_result_id"]}]}


@agent.tool("budget_what_if", "Re-run a stored run's inputs with another budget (current "
            "data; nothing is saved).",
            {"type": "object", "required": ["budget"],
             "properties": {"budget": {"type": "number", "minimum": 0},
                            "run_id": {"type": "string"}}})
def budget_what_if(ctx, budget: float, run_id: str | None = None):
    r = _run(ctx, run_id)
    p = {**r.params, "budget": {**r.params["budget"], "value": float(budget),
                                "source": "what-if (not an allocation)"}}
    res = svc.run(ctx.db, ctx.db.get(Project, ctx.project_id), p)
    base = r.result.get("portfolios", {})
    diff = {}
    for name, port in res.get("portfolios", {}).items():
        old = base.get(name, {})
        if port.get("status") != "solved":
            diff[name] = {"status": port.get("status"), "reasons": port.get("reasons")}
            continue
        now_ids, old_ids = set(port["selected_ids"]), set(old.get("selected_ids", []))
        labels = {a["id"]: a["label"] for a in res["alternatives"]}
        diff[name] = {"total_cost": port["total_cost"],
                      "water_conserved_m3": port["water_conserved_m3"],
                      "added": sorted(labels[i] for i in now_ids - old_ids),
                      "dropped": sorted(labels[i] for i in old_ids - now_ids)}
    return {"answer": {"budget": budget, "stored_budget": r.params["budget"]["value"],
                       "portfolios": diff, "saved": False,
                       "note": "Uses the current stored results, which may differ from "
                               "those of the original run."},
            "citations": _cite(r)}
