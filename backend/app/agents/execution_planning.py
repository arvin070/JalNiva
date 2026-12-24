"""M28 Execution Planning Agent: explains stored execution plans — critical path, what
blocks a task, procurement dates, resource peaks and the maintenance calendar.

It never records approvals, inspections or progress, never marks a task ready that lacks
its recorded permissions and approvals, and never changes the plan."""

import uuid

from app.agents.base import Agent, AgentContext
from app.core.exceptions import NotFoundError
from app.execution import service as svc
from app.models.execution import ExecutionPlan

agent = Agent(
    name="execution_planning",
    purpose="Explain preliminary execution plans: critical path, task readiness and its "
            "blockers, procurement timing, resource peaks and maintenance dates.",
    guardrails=["Preliminary planning only; not an approved work programme.",
                "Never records or assumes permissions, sanctions, budget releases or "
                "inspections — those are entered by authorised officers.",
                "A construction task is ready only when its recorded permissions, approvals "
                "and budget release exist.",
                "Does not certify construction quality or safety."],
)

PLAN = {"type": "object", "required": ["plan_id"],
        "properties": {"plan_id": {"type": "string"}}}


def _plan(ctx: AgentContext, plan_id: str) -> ExecutionPlan:
    p = ctx.db.get(ExecutionPlan, uuid.UUID(plan_id))
    if p is None or p.project_id != ctx.project_id:
        raise NotFoundError("Execution plan not found in this project")
    return p


def _cite(p: ExecutionPlan) -> list[dict]:
    return [{"execution_plan": str(p.id), "revision": p.revision,
             "boq_document_id": str(p.boq_document_id)}]


@agent.tool("critical_path", "Critical tasks, finish date and missing inputs.", PLAN)
def critical_path(ctx, plan_id: str):
    p = _plan(ctx, plan_id)
    r = p.result
    crit = [{"id": t["id"], "name": t["name"], "start": t["early_start"],
             "finish": t["early_finish"]} for t in r["tasks"] if t["critical"]]
    return {"answer": {"finish_date": r["finish_date"], "duration_days": r["duration_days"],
                       "critical_path": crit, "complete": r["complete"],
                       "missing_parameters": r["missing_parameters"],
                       "stale": svc.stale(ctx.db, p)}, "citations": _cite(p)}


@agent.tool("task_readiness", "Status of each task and what blocks it (live records).",
            {"type": "object", "required": ["plan_id"],
             "properties": {"plan_id": {"type": "string"}, "task_id": {"type": "string"}}})
def task_readiness(ctx, plan_id: str, task_id: str | None = None):
    p = _plan(ctx, plan_id)
    rd = svc.readiness(ctx.db, p)
    tasks = rd["tasks"]
    if task_id:
        if task_id not in tasks:
            raise NotFoundError("Task not in this plan")
        tasks = {task_id: tasks[task_id]}
    return {"answer": {"tasks": tasks, "approvals": rd["approvals"],
                       "released_stages": rd["released_stages"],
                       "permission_items": rd["permissions"]["items"]},
            "citations": _cite(p) + [{"permission_registry": rd["permissions"].get(
                "registry", {}).get("version")}]}


@agent.tool("procurement_schedule", "Order-by and need-by dates for materials.", PLAN)
def procurement_schedule(ctx, plan_id: str):
    p = _plan(ctx, plan_id)
    return {"answer": p.result["procurement"], "citations": _cite(p)}


@agent.tool("resource_peaks", "Monthly crew and machine needs and over-allocation.", PLAN)
def resource_peaks(ctx, plan_id: str):
    p = _plan(ctx, plan_id)
    res = p.result["resources"]
    return {"answer": {"by_month": {m: {k: v[k] for k in ("peak_crew", "peak_machines",
                                                           "person_days", "machine_days")}
                                    | {"over_pool_days": len(v["over_pool_days"])}
                                    for m, v in res["by_month"].items()},
                       "labour_pool_persons": res["labour_pool_persons"],
                       "warnings": [w for w in p.result["warnings"] if "labour" in w]},
            "citations": _cite(p)}


@agent.tool("maintenance_calendar", "Maintenance events for the next years.",
            {"type": "object", "required": ["plan_id"],
             "properties": {"plan_id": {"type": "string"},
                            "years": {"type": "integer", "minimum": 1, "maximum": 50}}})
def maintenance_calendar(ctx, plan_id: str, years: int | None = None):
    p = _plan(ctx, plan_id)
    return {"answer": svc.maintenance(ctx.db, p, years), "citations": _cite(p)}

