"""M27 service: assemble portfolio alternatives from stored results, screen them, and run
the optimiser.

Sources, per alternative (a concept-reviewed M20 design at an M11 candidate site)
- benefit: the newest M21 water-storage row for that design (scenario and metric chosen by
  the officer), and R = the runoff of the site's own catchment in that scenario;
- shared-runoff network: downstream links of an M22 scenario run (which sites drain into
  which);
- cost: the newest M26 estimate priced from a BOQ of that design (capital or lifecycle,
  expected or high scenario);
- feasibility status and open critical issues (M19), environmental risk and blocking
  (M16), land feasibility and status (M17);
- beneficiaries: households per village and villages served per site, supplied by
  officers with their sources. The system holds no population data.
Nothing missing is assumed: an alternative without a value it needs is excluded, with the
reason.
"""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.costing import service as cost_svc
from app.models.boq import BoqDocument
from app.models.costing import CostEstimate
from app.models.design import DesignRecord
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.portfolio import engine as pe
from app.services.site_params import latest_result

KIND = "portfolio_optimization"
NOTICE = ("DECISION SUPPORT for prioritising works within a budget. Not a sanction, budget "
          "allocation, administrative approval or engineering certification. Benefits are "
          "modelled estimates for one season of the chosen runoff scenario; costs are "
          "indicative M26 estimates.")
DEFAULT_FEASIBILITY = ("recommended_for_field_verification", "conditionally_suitable")


def _latest(db: Session, pid, kind: str, rid=None) -> AnalysisResult | None:
    q = select(AnalysisResult).where(AnalysisResult.project_id == pid,
                                     AnalysisResult.kind == kind)
    if rid:
        q = q.where(AnalysisResult.id == rid)
    return db.scalar(q.order_by(AnalysisResult.created_at.desc()).limit(1))


def storage_row(db: Session, pid, design_id: str) -> dict | None:
    for r in db.scalars(select(AnalysisResult).where(
            AnalysisResult.project_id == pid, AnalysisResult.kind == "water_storage")
            .order_by(AnalysisResult.created_at.desc()).limit(50)):
        for row in (r.result.get("candidates") or {}).values():
            if row.get("status") == "estimated" and \
                    (row.get("design") or {}).get("design_id") == design_id:
                return {**row, "_result_id": str(r.id)}
    return None


def cost_estimate(db: Session, design_id) -> tuple[CostEstimate | None, list[str]]:
    ests = list(db.scalars(select(CostEstimate).join(
        BoqDocument, BoqDocument.id == CostEstimate.boq_document_id).where(
        BoqDocument.design_record_id == design_id).order_by(CostEstimate.updated_at.desc())))
    for e in ests:
        st = cost_svc.stale_reasons(db, e)
        if not st:
            return e, []
    return (ests[0], cost_svc.stale_reasons(db, ests[0])) if ests else (None, [])


def upstream_sets(network: dict[str, dict]) -> dict[str, set]:
    """For each site k: k and every site whose downstream chain reaches k."""
    up = {k: {k} for k in network}
    for k in network:
        j, seen = network[k].get("downstream"), {k}
        while j and j in network and j not in seen:
            up[j].add(k)
            seen.add(j)
            j = network[j].get("downstream")
    return up


def _num(x) -> float | None:
    return float(x) if isinstance(x, int | float) else None


def gather(db: Session, project, p: dict[str, Any]) -> dict[str, Any]:
    pid = project.id
    scen_res = _latest(db, pid, "hydro_scenarios", p.get("scenario_result_id"))
    network = (scen_res.result.get("network") if scen_res else None) or {}
    designs = list(db.scalars(select(DesignRecord).where(
        DesignRecord.project_id == pid, DesignRecord.status == "concept_reviewed")
        .order_by(DesignRecord.created_at)))
    if p.get("design_ids"):
        want = {str(d) for d in p["design_ids"]}
        designs = [d for d in designs if str(d.id) in want]
    scen, metric = p.get("benefit_scenario"), p.get("benefit_metric") or "captured_m3"
    allowed = set(p.get("allowed_feasibility") or DEFAULT_FEASIBILITY)
    budget_cur = (p.get("budget") or {}).get("currency", "INR")
    villages_hh = {k: float(v["households"]) for k, v in (p.get("villages") or {}).items()}
    service = p.get("service_areas") or {}
    must_in = {str(x) for x in p.get("must_include") or []}
    must_out = {str(x) for x in p.get("must_exclude") or []}
    rows, eligible, demo_used = [], [], False
    for d in designs:
        did = str(d.id)
        c = db.get(CandidateSite, d.candidate_site_id) if d.candidate_site_id else None
        cid = str(c.id) if c else None
        label = f"{(c.candidate_code if c else None) or (cid or '?')[:8]} · " \
                f"{d.structure_type} · {d.title}"
        why: list[str] = []
        flags: list[str] = []
        row: dict[str, Any] = {"id": did, "design_id": did, "candidate_id": cid,
                               "label": label, "structure_type": d.structure_type,
                               "title": d.title, "sources": {}}
        if c is None:
            rows.append({**row, "eligible": False, "excluded_because": [
                "design is not linked to a candidate site"]})
            continue
        if did in must_out:
            why.append("excluded by officer")
        fz = latest_result(db, pid, "feasibility_decision", c.id)
        if fz is None:
            why.append("no feasibility decision (M19)")
        else:
            row["feasibility_status"] = fz["status"]
            row["sources"]["feasibility"] = fz["_result_id"]
            if fz["status"] not in allowed:
                why.append(f"feasibility status '{fz['status']}' is not in the allowed set")
        env = latest_result(db, pid, "environmental_screening", c.id)
        env_risk = _num((env or {}).get("risk_score"))
        if env is None:
            flags.append("environmental screening missing: risk counted as 1 (worst)")
        else:
            row["sources"]["environment"] = env["_result_id"]
            if env.get("blocking"):
                why.append("blocking environmental constraint (M16)")
        if env_risk is None:
            env_risk = 1.0
        if p.get("max_environmental_risk") is not None and env_risk > \
                p["max_environmental_risk"]:
            why.append(f"environmental risk {env_risk:.2f} above the officer limit "
                       f"{p['max_environmental_risk']}")
        land = latest_result(db, pid, "land_analysis", c.id)
        land_f = _num((land or {}).get("land_feasibility"))
        if land is None:
            flags.append("land analysis missing: land feasibility counted as 0")
        else:
            row["sources"]["land"] = land["_result_id"]
            row["land_status"] = land.get("land_status")
            if land.get("land_status") == "disputed":
                why.append("land status disputed (M17)")
        if land_f is None:
            land_f = 0.0
        if p.get("min_land_feasibility") is not None and land_f < p["min_land_feasibility"]:
            why.append(f"land feasibility {land_f:.2f} below the officer minimum "
                       f"{p['min_land_feasibility']}")
        # benefit and catchment runoff (M21)
        ws = storage_row(db, pid, did)
        benefit = cap = None
        if ws is None:
            why.append("no water-storage estimate (M21) for this design")
        else:
            row["sources"]["water_storage"] = ws["_result_id"]
            bal = (ws.get("water_balance") or {}).get("scenarios") or {}
            avail = (ws.get("available_runoff") or {}).get("volume_m3") or {}
            if scen is None:
                scen = "dependable_75pct" if "dependable_75pct" in bal else None
            if scen is None or scen not in bal:
                why.append(f"benefit scenario {scen!r} not in the M21 water balance "
                           f"(available: {', '.join(sorted(bal)) or 'none'})")
            else:
                benefit = _num(bal[scen].get(metric))
                cap = _num(avail.get(scen))
                if benefit is None:
                    why.append(f"M21 gives no {metric} for scenario '{scen}'")
                if cap is None:
                    why.append("no catchment runoff for the site in M21")
        if network and cid not in network:
            why.append("not in the M22 scenario network: runoff shared with other sites "
                       "cannot be checked")
        elif not network:
            why.append("no M22 scenario run: shared upstream runoff cannot be checked")
        # cost (M26)
        est, stale = cost_estimate(db, d.id)
        cost = lcc = life = None
        if est is None:
            why.append("no cost estimate (M26) for this design")
        else:
            row["sources"]["cost_estimate"] = str(est.id)
            r = est.result
            row["cost_label"] = r.get("label")
            if stale:
                why.append("cost estimate is stale: " + "; ".join(stale))
            if r.get("contains_demonstration_rates"):
                if p.get("allow_demonstration_costs"):
                    flags.append("cost uses DEMONSTRATION rates")
                else:
                    why.append("cost estimate uses DEMONSTRATION rates")
            if r.get("currency") and r["currency"] != budget_cur:
                why.append(f"cost currency {r['currency']} differs from the budget's")
            unpriced = (r.get("completeness") or {}).get("unpriced_codes") or []
            if unpriced:
                msg = f"{len(unpriced)} BOQ line(s) unpriced: cost understated"
                (why if p.get("require_complete_costs", True) else flags).append(msg)
            sc = p.get("cost_scenario") or "expected"
            lc = r.get("lifecycle") or {}
            cost = (r.get("capital") or {}).get(sc)
            if lc.get("status") == "computed":
                lcc = lc["scenarios"][sc]["present_value"]
                life = lc["design_life_years"]
            else:
                flags.append("lifecycle cost not computed: capital used, cost per m³ unknown")
            if (p.get("budget_basis") or "capital") == "lifecycle_pv":
                if lcc is None:
                    why.append("budget basis is lifecycle cost but the estimate has none")
                cost = lcc
            if est.status != "reviewed":
                flags.append(f"cost estimate not reviewed ({est.status})")
        cpm = round(lcc / (benefit * life), 2) if lcc and benefit and life else None
        if p.get("max_cost_per_m3") is not None and cpm is not None and \
                cpm > p["max_cost_per_m3"]:
            why.append(f"lifecycle cost per m³ {cpm} above the officer limit "
                       f"{p['max_cost_per_m3']}")
        boq = db.get(BoqDocument, est.boq_document_id) if est else None
        ready = {"boq_reviewed": bool(boq and boq.status == "reviewed"),
                 "cost_estimate_reviewed": bool(est and est.status == "reviewed"),
                 "feasibility_recommended": bool(fz and fz["status"] ==
                                                 "recommended_for_field_verification"),
                 "no_open_critical_issues": bool(fz and not any(
                     i.get("severity") == "critical" for i in fz.get("unresolved_issues",
                                                                     [])))}
        sa = service.get(cid) or {}
        vil = list(sa.get("villages") or [])
        unknown_v = [v for v in vil if v not in villages_hh]
        if unknown_v:
            flags.append(f"villages without household figures: {', '.join(unknown_v)}")
        if not vil:
            flags.append("no service area given: no beneficiaries counted")
        row.update({"benefit_m3": benefit, "benefit_scenario": scen, "benefit_metric": metric,
                    "runoff_cap_m3": cap, "cost": cost, "lifecycle_pv": lcc,
                    "life_years": life, "cost_per_m3": cpm, "land": land_f,
                    "env_risk": env_risk, "readiness_components": ready,
                    "readiness": sum(ready.values()) / len(ready), "villages": vil,
                    "service_area_source": sa.get("source"), "flags": flags,
                    "must_include": did in must_in, "eligible": not why,
                    "excluded_because": why})
        rows.append(row)
        if not why:
            demo_used = demo_used or bool(est and est.result.get("contains_demonstration_rates"))
            eligible.append({**row, "site": cid, "lifecycle_pv": lcc if lcc is not None
                             else cost, "life_years": life or 1})
    bad_must = [r for r in rows if r["id"] in must_in and not r["eligible"]]
    if bad_must:
        raise ValidationAppError("Mandatory alternatives are not eligible", details={
            "alternatives": [{"id": r["id"], "label": r["label"],
                              "excluded_because": r["excluded_because"]} for r in bad_must]})
    elig_sites = {a["site"] for a in eligible}
    up = {k: s & elig_sites for k, s in upstream_sets(network).items() if k in elig_sites}
    return {"rows": rows, "eligible": eligible, "households": villages_hh, "upstream": up,
            "scenario_result_id": str(scen_res.id) if scen_res else None,
            "benefit_scenario": scen, "demonstration_costs": demo_used}


def run(db: Session, project, p: dict[str, Any]) -> dict[str, Any]:
    g = gather(db, project, p)
    opt = pe.optimise(g["eligible"], {**p, "budget": p["budget"]["value"]},
                      g["households"], g["upstream"])
    labels = {r["id"]: r["label"] for r in g["rows"]}
    for port in opt.get("portfolios", {}).values():
        for k in ("selected", "rejected"):
            for x in port.get("decisions", {}).get(k, []):
                x["label"] = labels[x["id"]]
        if "selected_ids" in port:
            port["selected"] = [{"id": i, "label": labels[i]} for i in port["selected_ids"]]
    excluded = [{"id": r["id"], "label": r["label"], "reasons": r["excluded_because"]}
                for r in g["rows"] if not r["eligible"]]
    connected = [{"site": k, "upstream_sites": sorted(s - {k})}
                 for k, s in g["upstream"].items() if len(s) > 1]
    return {"label": "DEMONSTRATION COSTS — illustrative" if g["demonstration_costs"]
            else "DECISION SUPPORT",
            "notice": NOTICE, "budget": p["budget"],
            "budget_basis": p.get("budget_basis") or "capital",
            "cost_scenario": p.get("cost_scenario") or "expected",
            "benefit": {"scenario": g["benefit_scenario"],
                        "metric": p.get("benefit_metric") or "captured_m3",
                        "unit": "m³ per season of the M21 runoff scenario"},
            "inputs": {"scenario_result_id": g["scenario_result_id"]},
            "alternatives": g["rows"], "excluded": excluded,
            "shared_catchments": connected, **opt,
            "method": "Mixed-integer programme, OR-Tools SCIP (single thread, deterministic). "
                      "Water in a catchment shared by several selected sites is counted "
                      "once: their combined capture is capped by that catchment's runoff.",
            "limitations": [
                "Benefits are standalone M21 seasonal estimates capped by catchment runoff; "
                "timing of spills between structures is not optimised (see M22 for the "
                "daily cascade of a chosen portfolio).",
                "Beneficiary figures are officer-supplied; households are counted once per "
                "village however many sites serve it.",
                "Readiness is the share of four recorded checks (BOQ reviewed, cost "
                "reviewed, feasibility recommended, no open critical issue).",
                "Balanced-portfolio weights are a policy choice and are reported."]}


def validate_params(p: dict) -> dict:
    b = p.get("budget") or {}
    if b.get("value") is None or not b.get("source") or float(b["value"]) < 0:
        raise ValidationAppError("budget needs value ≥ 0 and source (e.g. allocation order)")
    for k, v in (p.get("villages") or {}).items():
        if not isinstance(v, dict) or v.get("households") is None or not v.get("source"):
            raise ValidationAppError(f"village '{k}' needs households and source")
    for k, v in (p.get("service_areas") or {}).items():
        try:
            uuid.UUID(k)
        except ValueError as e:
            raise ValidationAppError(f"service_areas key {k!r} must be a candidate id") from e
        if not v.get("source"):
            raise ValidationAppError(f"service area of {k} needs a source")
    w = p.get("weights") or {}
    if any(k not in pe.DEFAULT_WEIGHTS or v < 0 for k, v in w.items()):
        raise ValidationAppError(f"weights: non-negative values for "
                                 f"{', '.join(pe.DEFAULT_WEIGHTS)}")
    return p
