"""M34 Hydrology Agent: runoff, water storage and recharge from stored M09/M21 results."""

from sqlalchemy import select

from app.agents.base import Agent
from app.agents.geospatial import site_by_code
from app.core.exceptions import NotFoundError
from app.models.hydro import AnalysisResult
from app.services.site_params import latest_result

agent = Agent(
    name="hydrology",
    purpose="Report stored runoff, storage and recharge estimates with their assumptions.",
    guardrails=["Runoff, storage and recharge are model estimates, not measurements.",
                "No new hydrological calculation is run by the assistant."],
)


def _latest(ctx, kinds):
    return ctx.db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id == ctx.project_id, AnalysisResult.kind.in_(kinds))
        .order_by(AnalysisResult.created_at.desc()).limit(1))


@agent.tool("runoff_summary", "Latest seasonal (and event) runoff estimate for the project.",
            {"type": "object", "properties": {}})
def runoff_summary(ctx):
    out, cites = {}, []
    for label, kinds in (("seasonal", ("runoff_seasonal", "runoff_season")),
                         ("event", ("runoff_event",))):
        r = _latest(ctx, kinds)
        if r is None:
            continue
        agg = r.result.get("aggregate") or {}
        out[label] = {"area_km2": agg.get("area_km2"), "runoff_mm": agg.get("runoff_mm"),
                      "runoff_volume_m3": agg.get("runoff_volume_m3"),
                      "season": (r.result.get("rainfall") or {}).get("season"),
                      "warnings": r.result.get("warnings", [])}
        cites.append({"result_id": str(r.id), "kind": r.kind})
    if not out:
        raise NotFoundError("No runoff estimate stored (M09)")
    return {"answer": out, "citations": cites}


@agent.tool("site_storage", "Storage, captured water and recharge estimate for one site.",
            {"type": "object", "required": ["candidate_code"],
             "properties": {"candidate_code": {"type": "string"}}})
def site_storage(ctx, candidate_code: str):
    c = site_by_code(ctx, candidate_code)
    ws = latest_result(ctx.db, ctx.project_id, "water_storage", c.id)
    if not ws:
        raise NotFoundError(f"No water-storage estimate (M21) for {candidate_code}")
    st = ws.get("storage") or {}
    rech = ws.get("estimated_recharge") or {}
    return {"answer": {"candidate_code": c.candidate_code, "status": ws.get("status"),
                       "gross_storage_m3": st.get("gross_m3"), "dead_storage_m3": st.get("dead_m3"),
                       "recharge_range_m3": rech.get("range_m3"),
                       "recharge_basis": rech.get("basis"),
                       "limitations": ws.get("limitations", [])},
            "citations": [{"result_id": ws["_result_id"], "kind": "water_storage"}]}
