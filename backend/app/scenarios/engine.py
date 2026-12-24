"""M22 hydrological scenario engine (pure functions).

A daily, mass-conserving water balance over a network of proposed structures linked by
the flow model. Each structure is a storage bucket with an elevation–area–volume curve
(M21); inflow = local incremental catchment runoff + outflow (spill) of the structures
directly upstream. Losses are evaporation and percolation on the wetted area. "Before
works" passes all runoff straight downstream.

CONCEPTUAL SCENARIOS ONLY: daily steps cannot represent flood peaks, and nothing here is
a flood forecast or a safety assessment.
"""

from typing import Any

import numpy as np

SCENARIO_KINDS = ("baseline", "dry", "normal", "heavy", "future")


def scenario_depths(runoff_mm: dict[str, float], future: list[dict] | None,
                    ) -> dict[str, dict[str, Any]]:
    """Season runoff depth per scenario from M09 percentiles (+ rainfall sensitivity)."""
    out: dict[str, dict[str, Any]] = {}
    if runoff_mm.get("dependable_75pct") is not None:
        out["baseline"] = {"runoff_mm": runoff_mm["dependable_75pct"],
                           "basis": "75% dependable season runoff (M09)"}
    for k in ("dry", "normal", "heavy"):
        if runoff_mm.get(k) is not None:
            out[k] = {"runoff_mm": runoff_mm[k], "basis": f"M09 '{k}' percentile season"}
        elif k == "normal" and runoff_mm.get("median") is not None:
            out[k] = {"runoff_mm": runoff_mm["median"],
                      "basis": "M09 median season (no 'normal' percentile in the result)"}
    ref = runoff_mm.get("normal", runoff_mm.get("median"))
    for f in future or []:
        if ref is None:
            break
        change, e = float(f["rainfall_change_pct"]), float(f.get("runoff_elasticity", 1.0))
        q = max(0.0, ref * (1 + e * change / 100))
        out[f"future_{change:+g}pct"] = {
            "runoff_mm": round(q, 2), "kind": "future",
            "basis": f"SENSITIVITY: normal-season runoff × (1 + {e:g} × {change:+g}%); not a "
                     "climate projection", "rainfall_change_pct": change, "elasticity": e}
    return out


def daily_pattern(days: int, rain: list[float] | None, threshold: float = 2.5
                  ) -> tuple[np.ndarray, str]:
    """Weights summing to 1 over the season's days."""
    if rain and len(rain) == days:
        r = np.clip(np.asarray(rain, float) - threshold, 0, None)
        if r.sum() > 0:
            return r / r.sum(), "daily rainfall above 2.5 mm in the representative year"
    return np.full(days, 1.0 / days), "uniform over the season (no daily rainfall pattern)"


def _area(curve: list[dict], v: float) -> float:
    return float(np.interp(v, [r["volume_m3"] for r in curve], [r["area_m2"] for r in curve]))


def network_balance(nodes: dict[str, dict], order: list[str], local_m3: dict[str, np.ndarray],
                    evap_mm_day: np.ndarray | None, with_works: bool = True
                    ) -> dict[str, Any]:
    """nodes[id] = {downstream: id|None, curve, gross_m3, dead_m3, perc_mm_day,
    capacity_m3s|None}; order = upstream → downstream. Returns per-node daily series and
    totals, and a global mass-balance check."""
    n_days = len(next(iter(local_m3.values())))
    s = dict.fromkeys(order, 0.0)
    series = {k: {"storage_m3": [], "outflow_m3": [], "inflow_m3": []} for k in order}
    tot = {k: {"inflow_m3": 0.0, "outflow_m3": 0.0, "evaporation_m3": 0.0, "recharge_m3": 0.0,
               "spill_days": 0, "max_daily_spill_m3": 0.0, "upstream_inflow_m3": 0.0}
           for k in order}
    worst = 0.0
    for d in range(n_days):
        out_today: dict[str, float] = {}
        for k in order:
            nd = nodes[k]
            up = sum(out_today[u] for u in order if nodes[u]["downstream"] == k
                     and u in out_today)
            q_in = float(local_m3[k][d]) + up
            tot[k]["upstream_inflow_m3"] += up
            s0 = s[k]
            if not with_works:
                out_today[k] = q_in
                tot[k]["inflow_m3"] += q_in
                tot[k]["outflow_m3"] += q_in
                series[k]["inflow_m3"].append(round(q_in, 2))
                series[k]["outflow_m3"].append(round(q_in, 2))
                series[k]["storage_m3"].append(0.0)
                continue
            v = s0 + q_in
            spill = max(0.0, v - nd["gross_m3"])
            v -= spill
            ev = 0.0
            if evap_mm_day is not None:
                ev = min(v, _area(nd["curve"], v) * float(evap_mm_day[d]) / 1000)
                v -= ev
            pc = 0.0
            if nd.get("perc_mm_day"):
                pc = min(v, _area(nd["curve"], v) * nd["perc_mm_day"] / 1000)
                v -= pc
            s[k] = v
            out_today[k] = spill
            t = tot[k]
            t["inflow_m3"] += q_in
            t["outflow_m3"] += spill
            t["evaporation_m3"] += ev
            t["recharge_m3"] += pc
            if spill > 0:
                t["spill_days"] += 1
                t["max_daily_spill_m3"] = max(t["max_daily_spill_m3"], spill)
            worst = max(worst, abs(s0 + q_in - spill - ev - pc - v))
            series[k]["inflow_m3"].append(round(q_in, 2))
            series[k]["outflow_m3"].append(round(spill, 2))
            series[k]["storage_m3"].append(round(v, 2))
    local = sum(float(v.sum()) for v in local_m3.values())
    terminal = [k for k in order if nodes[k]["downstream"] is None]
    leaving = sum(tot[k]["outflow_m3"] for k in terminal)
    losses = sum(tot[k]["evaporation_m3"] + tot[k]["recharge_m3"] for k in order)
    stored = sum(s.values())
    for k in order:
        t = tot[k]
        t["end_storage_m3"] = round(s[k], 2)
        t["closure_error_m3"] = round(t["inflow_m3"] - t["outflow_m3"] - t["evaporation_m3"]
                                      - t["recharge_m3"] - s[k], 4)
        for key in ("inflow_m3", "outflow_m3", "evaporation_m3", "recharge_m3",
                    "max_daily_spill_m3", "upstream_inflow_m3"):
            t[key] = round(t[key], 2)
        cap = nodes[k].get("capacity_m3s")
        t["peak_spill_m3s_daily_mean"] = round(t["max_daily_spill_m3"] / 86400, 4)
        t["overflow_indicators"] = _indicators(t, cap, nodes[k]["gross_m3"], with_works)
    return {"nodes": tot, "series": series,
            "mass_balance": {"runoff_in_m3": round(local, 2), "leaving_network_m3":
                             round(leaving, 2), "losses_m3": round(losses, 2),
                             "stored_m3": round(stored, 2),
                             "error_m3": round(local - leaving - losses - stored, 4),
                             "max_daily_node_error_m3": round(worst, 6)}}


def _indicators(t: dict, cap_m3s: float | None, gross: float, with_works: bool) -> list[str]:
    if not with_works:
        return []
    out = []
    if t["spill_days"]:
        out.append(f"spills on {t['spill_days']} day(s)")
    if t["upstream_inflow_m3"] > 0 and t["spill_days"]:
        out.append("receives spill from upstream structures (cascade)")
    if cap_m3s is not None and t["peak_spill_m3s_daily_mean"] > cap_m3s:
        out.append("daily-mean spill exceeds the conceptual weir capacity: specialist "
                   "hydraulic assessment required")
    elif cap_m3s is None and t["spill_days"]:
        out.append("weir capacity not assessed (needs an approved engineering template)")
    if gross and t["inflow_m3"] > 10 * gross:
        out.append("season inflow exceeds 10× storage: high spill frequency likely")
    return out
