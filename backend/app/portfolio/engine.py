"""M27 portfolio optimisation: a mixed-integer programme solved with OR-Tools (SCIP).

Decision variables
  x_a ∈ {0,1}   alternative a (a reviewed design at a candidate site) is funded
  v_a ≥ 0       water conserved by a inside the portfolio (m³ per season of the scenario)
  y_v ∈ [0,1]   village v is served by at least one funded alternative

Constraints
  v_a ≤ B_a·x_a                       B_a = standalone benefit from M21
  Σ_{a at site s} x_a ≤ 1             one alternative per site
  Σ_{a at sites in U(k)} v_a ≤ R_k    for every site k: structures in k's catchment
                                      (k and everything upstream of it, M22 network) can
                                      together conserve no more than the runoff of that
                                      catchment R_k (M21). This is what stops shared
                                      upstream runoff being counted twice.
  Σ cost_a·x_a ≤ budget
  y_v ≤ Σ_{a serving v} x_a           households are counted once per village
  officer constraints: must include / exclude, max sites, required priority villages,
  conservation target.

Portfolios
  maximum_benefit   max Σ v, then (tie-break) min cost at that benefit
  minimum_cost      min Σ cost s.t. Σ v ≥ target, then max Σ v at that cost
  balanced          max weighted, normalised sum of water, households (priority villages
                    weighted), land feasibility, readiness, minus environmental risk and
                    cost share of the budget. Weights are reported with the result.

Everything is deterministic: the same inputs give the same portfolio.
"""

from typing import Any

from ortools.linear_solver import pywraplp

TOL = 1e-6
MAX_WHAT_IF = 40
DEFAULT_WEIGHTS = {"water": 0.35, "beneficiaries": 0.20, "land": 0.10, "readiness": 0.10,
                   "environment": 0.10, "cost": 0.15}


class Infeasible(Exception):
    pass


def _solver() -> pywraplp.Solver:
    s = pywraplp.Solver.CreateSolver("SCIP")
    s.SetNumThreads(1)
    s.SetTimeLimit(60_000)
    return s


def _solve(alts: list[dict], cfg: dict, objective: str, fix: dict[str, int] | None = None,
           bound: tuple[str, float] | None = None) -> dict[str, Any]:
    """One MILP solve. bound: ('benefit_min', V) or ('cost_max', C) for lexicographic steps."""
    s = _solver()
    fix = fix or {}
    x = {a["id"]: s.BoolVar(f"x_{i}") for i, a in enumerate(alts)}
    v = {a["id"]: s.NumVar(0, max(a["benefit_m3"], 0.0), f"v_{i}") for i, a in enumerate(alts)}
    for a in alts:
        s.Add(v[a["id"]] <= a["benefit_m3"] * x[a["id"]])
        if a["id"] in fix:
            s.Add(x[a["id"]] == fix[a["id"]])
        if a.get("must_include"):
            s.Add(x[a["id"]] == 1)
    sites: dict[str, list] = {}
    for a in alts:
        sites.setdefault(a["site"], []).append(a)
    for group in sites.values():
        s.Add(sum(x[a["id"]] for a in group) <= 1)
    caps = []
    for k, up in cfg["upstream"].items():
        members = [a for a in alts if a["site"] in up]
        cap = min((a["runoff_cap_m3"] for a in sites.get(k, [])), default=None)
        if members and cap is not None:
            caps.append((k, s.Add(sum(v[a["id"]] for a in members) <= cap), members, cap))
    cost = sum(a["cost"] * x[a["id"]] for a in alts)
    benefit = sum(v.values())
    if cfg.get("budget") is not None:
        s.Add(cost <= cfg["budget"])
    if cfg.get("max_sites"):
        s.Add(sum(x.values()) <= cfg["max_sites"])
    serve: dict[str, list] = {}
    for a in alts:
        for vil in a["villages"]:
            serve.setdefault(vil, []).append(x[a["id"]])
    y = {}
    for i, (vil, xs) in enumerate(sorted(serve.items())):
        y[vil] = s.NumVar(0, 1, f"y_{i}")
        s.Add(y[vil] <= sum(xs))
    for vil in cfg.get("required_villages", []):
        s.Add(sum(serve.get(vil, [])) >= 1)
    if cfg.get("target_m3") is not None and objective == "minimum_cost":
        s.Add(benefit >= cfg["target_m3"])
    if bound:
        s.Add(benefit >= bound[1] - TOL if bound[0] == "benefit_min" else cost <= bound[1] + TOL)
    hh = cfg["households"]
    pw = cfg["priority_weight"]
    pri = set(cfg.get("priority_villages", []))
    coverage = sum(hh.get(vil, 0) * (pw if vil in pri else 1) * yv for vil, yv in y.items())
    if objective == "maximum_benefit":
        s.Maximize(benefit if bound is None else -cost)
    elif objective == "minimum_cost":
        s.Minimize(cost if bound is None else -benefit)
    else:
        w, n = cfg["weights"], cfg["norm"]
        site_terms = sum(x[a["id"]] * (w["land"] * a["land"] + w["readiness"] * a["readiness"]
                                       - w["environment"] * a["env_risk"]) for a in alts)
        s.Maximize(w["water"] * benefit / n["water"]
                   + w["beneficiaries"] * coverage / n["households"]
                   + site_terms / n["sites"] - w["cost"] * cost / n["cost"])
    st = s.Solve()
    if st not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
        raise Infeasible("no portfolio satisfies all constraints")
    xv = {k: round(var.solution_value()) for k, var in x.items()}
    vv = {k: max(0.0, var.solution_value()) for k, var in v.items()}
    binding = [{"site": k, "cap_m3": cap,
                "members": [a["id"] for a in m if xv[a["id"]]]}
               for k, _c, m, cap in caps
               if sum(vv[a["id"]] for a in m) >= cap - max(1e-3, 1e-6 * cap)
               and sum(xv[a["id"]] for a in m) > 1]
    return {"x": xv, "v": vv, "objective": s.Objective().Value(),
            "status": "optimal" if st == pywraplp.Solver.OPTIMAL else "feasible",
            "binding_runoff": binding}


def solve(alts: list[dict], cfg: dict, objective: str, fix: dict | None = None) -> dict:
    if objective == "maximum_benefit":
        first = _solve(alts, cfg, objective, fix)
        return _solve(alts, cfg, objective, fix, ("benefit_min", sum(first["v"].values())))
    if objective == "minimum_cost":
        first = _solve(alts, cfg, objective, fix)
        c = sum(a["cost"] for a in alts if first["x"][a["id"]])
        return _solve(alts, cfg, objective, fix, ("cost_max", c))
    return _solve(alts, cfg, objective, fix)


def diagnose(alts: list[dict], cfg: dict) -> list[str]:
    out = []
    must = [a for a in alts if a.get("must_include")]
    if cfg.get("budget") is not None and sum(a["cost"] for a in must) > cfg["budget"]:
        out.append(f"mandatory alternatives cost {sum(a['cost'] for a in must):,.0f}, more "
                   f"than the budget {cfg['budget']:,.0f}")
    for vil in cfg.get("required_villages", []):
        if not any(vil in a["villages"] for a in alts):
            out.append(f"required priority village '{vil}' is served by no eligible "
                       "alternative")
    if len({a["site"] for a in must}) < len(must):
        out.append("two mandatory alternatives are at the same site")
    if cfg.get("max_sites") and len(must) > cfg["max_sites"]:
        out.append("more mandatory alternatives than the maximum number of sites")
    if not out:
        out.append("the combination of budget, target and mandatory constraints cannot be "
                   "met by the eligible alternatives")
    return out


def summarise(alts: list[dict], cfg: dict, sol: dict) -> dict[str, Any]:
    by = {a["id"]: a for a in alts}
    sel = [by[k] for k, on in sol["x"].items() if on]
    cost = sum(a["cost"] for a in sel)
    lcc = sum(a["lifecycle_pv"] for a in sel)
    water = sum(sol["v"][a["id"]] for a in sel)
    water_life = sum(sol["v"][a["id"]] * a["life_years"] for a in sel)
    vill = sorted({vil for a in sel for vil in a["villages"]})
    pri = set(cfg.get("priority_villages", []))
    return {"selected_ids": [a["id"] for a in sel], "sites": len(sel),
            "total_cost": round(cost, 2),
            "remaining_budget": round(cfg["budget"] - cost, 2)
            if cfg.get("budget") is not None else None,
            "lifecycle_cost_pv": round(lcc, 2),
            "water_conserved_m3": round(water, 1),
            "standalone_sum_m3": round(sum(a["benefit_m3"] for a in sel), 1),
            "shared_runoff_deduction_m3": round(sum(a["benefit_m3"] for a in sel) - water, 1),
            "lifecycle_cost_per_m3": round(lcc / water_life, 2) if water_life > 0 else None,
            "villages_served": vill,
            "priority_villages_served": sorted(pri & set(vill)),
            "priority_villages_missed": sorted(pri - set(vill)),
            "households_covered": sum(cfg["households"].get(vil, 0) for vil in vill),
            "mean_readiness": round(sum(a["readiness"] for a in sel) / len(sel), 3)
            if sel else None,
            "mean_land_feasibility": round(sum(a["land"] for a in sel) / len(sel), 3)
            if sel else None,
            "mean_environmental_risk": round(sum(a["env_risk"] for a in sel) / len(sel), 3)
            if sel else None,
            "binding_runoff_constraints": sol["binding_runoff"],
            "solver_status": sol["status"]}


def _objective_value(alts, cfg, objective, sol) -> float:
    sm = summarise(alts, cfg, sol)
    if objective == "maximum_benefit":
        return sm["water_conserved_m3"]
    if objective == "minimum_cost":
        return -sm["total_cost"]
    return sol["objective"]


def explain(alts: list[dict], cfg: dict, objective: str, sol: dict) -> dict[str, list]:
    """Reasons for every eligible alternative: why it was funded or not."""
    by = {a["id"]: a for a in alts}
    sm = summarise(alts, cfg, sol)
    chosen_site = {by[k]["site"]: by[k] for k, on in sol["x"].items() if on}
    base = _objective_value(alts, cfg, objective, sol)
    selected, rejected = [], []
    tests = sorted((a for a in alts if not sol["x"][a["id"]]),
                   key=lambda a: -a["benefit_m3"])
    tested = {a["id"] for a in tests[:MAX_WHAT_IF]}
    for a in alts:
        rid = a["id"]
        if sol["x"][rid]:
            why = []
            if a.get("must_include"):
                why.append("mandatory (officer constraint)")
            v = sol["v"][rid]
            why.append(f"conserves {v:,.0f} m³ in this portfolio"
                       + (f" (standalone {a['benefit_m3']:,.0f} m³; the rest is already "
                          "captured by connected selected structures)"
                          if a["benefit_m3"] - v > 1 else ""))
            if a["cost_per_m3"] is not None:
                why.append(f"lifecycle cost {a['cost_per_m3']:,.2f} per m³ (standalone)")
            p = sorted(set(a["villages"]) & set(cfg.get("priority_villages", [])))
            if p:
                why.append(f"serves priority village(s) {', '.join(p)}")
            selected.append({"id": rid, "reasons": why})
            continue
        why = []
        other = chosen_site.get(a["site"])
        if other:
            why.append(f"another alternative at the same site was chosen ({other['label']})")
        if sm["remaining_budget"] is not None and a["cost"] > sm["remaining_budget"] + TOL \
                and not other:
            why.append(f"cost {a['cost']:,.0f} exceeds the remaining budget "
                       f"{sm['remaining_budget']:,.0f}")
        if rid in tested:
            try:
                forced = solve(alts, cfg, objective, {rid: 1})
                fv = forced["v"][rid]
                delta = _objective_value(alts, cfg, objective, forced) - base
                unit = {"maximum_benefit": "m³ conserved", "minimum_cost": "cost (negative = "
                        "dearer)"}.get(objective, "balanced score")
                why.append(f"funding it instead changes the objective by {delta:,.4g} {unit}")
                if a["benefit_m3"] - fv > 1:
                    why.append(f"shared upstream runoff: it would add only {fv:,.0f} of its "
                               f"standalone {a['benefit_m3']:,.0f} m³ next to the selected "
                               "structures")
            except Infeasible:
                why.append("cannot be added without breaking the budget or a mandatory "
                           "constraint")
        else:
            why.append("lower standalone benefit than the alternatives tested individually")
        rejected.append({"id": rid, "reasons": why})
    return {"selected": selected, "rejected": rejected}


def config(alts: list[dict], p: dict, households: dict[str, float],
           upstream: dict[str, set]) -> dict[str, Any]:
    w = {**DEFAULT_WEIGHTS, **(p.get("weights") or {})}
    tot = sum(w.values()) or 1.0
    w = {k: v / tot for k, v in w.items()}
    sites = {a["site"] for a in alts}
    return {"budget": p.get("budget"), "max_sites": p.get("max_sites"),
            "target_m3": p.get("conservation_target_m3"),
            "priority_villages": list(p.get("priority_villages") or []),
            "required_villages": [v for v in p.get("priority_villages") or []
                                  if p.get("priority_mode") == "require"],
            "priority_weight": float(p.get("priority_weight") or 2.0),
            "households": households, "upstream": upstream, "weights": w,
            "norm": {"water": max(sum(a["benefit_m3"] for a in alts), 1.0),
                     "households": max(sum(households.values()) * 2.0, 1.0),
                     "sites": max(len(sites), 1),
                     "cost": max(p.get("budget") or sum(a["cost"] for a in alts), 1.0)}}


def optimise(alts: list[dict], p: dict, households: dict[str, float],
             upstream: dict[str, set]) -> dict[str, Any]:
    cfg = config(alts, p, households, upstream)
    out: dict[str, Any] = {"weights": cfg["weights"], "portfolios": {}}
    if not alts:
        out["error"] = "no eligible alternatives"
        return out
    try:
        maxb = solve(alts, cfg, "maximum_benefit")
    except Infeasible:
        out["infeasible"] = diagnose(alts, cfg)
        return out
    vmax = sum(maxb["v"].values())
    target = cfg["target_m3"]
    basis = "officer conservation target"
    if target is None:
        target = round(vmax * float(p.get("min_cost_share_of_max") or 0.8), 1)
        basis = (f"{100 * float(p.get('min_cost_share_of_max') or 0.8):g}% of the maximum "
                 "achievable benefit (no officer target given)")
    cfg["target_m3"] = target
    for name in ("maximum_benefit", "minimum_cost", "balanced"):
        try:
            sol = maxb if name == "maximum_benefit" else solve(alts, cfg, name)
        except Infeasible:
            out["portfolios"][name] = {"status": "infeasible",
                                       "reasons": diagnose(alts, cfg)
                                       + ([f"target {target:,.0f} m³ exceeds the maximum "
                                           f"achievable {vmax:,.0f} m³"]
                                          if name == "minimum_cost" and target > vmax
                                          else [])}
            continue
        out["portfolios"][name] = {"status": "solved", **summarise(alts, cfg, sol),
                                   "decisions": explain(alts, cfg, name, sol)}
    out["portfolios"]["minimum_cost"]["target_m3"] = target
    out["portfolios"]["minimum_cost"]["target_basis"] = basis
    out["max_achievable_m3"] = round(vmax, 1)
    return out
