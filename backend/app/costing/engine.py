"""M26 cost arithmetic: pure, deterministic and explainable.

Nothing here knows a rate. The service resolves each rate from a stored schedule (with its
source, adjustments and flags) and passes it in; this module only multiplies, sums,
applies the sourced percentages and discounts the lifecycle series.

Scenarios
- expected: BOQ quantity × the chosen (primary) rate;
- low / high: quantity ∓ the sourced quantity range, × the lowest / highest of the primary
  and alternative rates (in the same unit). With no alternatives and no range supplied,
  low = expected = high and the result says the range is not determined.
"""

from datetime import date
from typing import Any

SCENARIOS = ("low", "expected", "high")
COST_CATEGORIES = ("materials", "labour", "machinery", "transport", "civil_works", "land",
                   "mitigation", "other")
RATE_CATEGORIES = (*COST_CATEGORIES, "maintenance")
BOQ_TO_COST = {"site_preparation": "civil_works", "excavation": "civil_works",
               "earthwork": "civil_works", "materials": "materials", "transport": "transport",
               "labour": "labour", "machinery": "machinery", "restoration": "mitigation",
               "environmental_mitigation": "mitigation"}

PARAMETERS = {
    "contingency_pct": "Contingency on works (not land), % — from the adopted norm",
    "quantity_range_pct_surveyed": "± range on quantities from surveyed/tested inputs, %",
    "quantity_range_pct_unverified": "± range on quantities from GIS estimates, engineer "
                                     "judgement or manual entries, %",
    "design_life_years": "Design life for the lifecycle estimate, years",
    "discount_rate_pct": "Real discount rate for present values, %/year",
    "maintenance_pct_of_capital": "Annual maintenance as % of works capital",
    "annual_maintenance_amount": "Annual maintenance amount (instead of a %)",
}

_ALIASES = {
    "cum": "m3", "cu.m": "m3", "cu.m.": "m3", "cubicmetre": "m3", "m^3": "m3",
    "sqm": "m2", "sq.m": "m2", "sq.m.": "m2", "squaremetre": "m2", "m^2": "m2",
    "rm": "m", "rmt": "m", "metre": "m", "meter": "m", "lm": "m",
    "nos": "item", "no": "item", "no.": "item", "each": "item", "ls": "item",
    "lumpsum": "item", "job": "item",
    "manday": "person-days", "mandays": "person-days", "person-day": "person-days",
    "day": "person-days", "days": "person-days",
    "hr": "h", "hrs": "h", "hour": "h", "hours": "h",
    "bag": "bags", "tkm": "t-km", "t.km": "t-km", "tonne-km": "t-km",
    "cum-km": "m3-km", "m3km": "m3-km", "m3.km": "m3-km",
    "tonne": "t", "mt": "t", "ha": "ha", "hectare": "ha", "year": "year", "yr": "year",
}


def norm_unit(u: str | None) -> str:
    s = (u or "").strip().lower().replace(" ", "").replace("³", "3").replace("²", "2")
    return _ALIASES.get(s, s)


def effective_on(frm: date, to: date | None, on: date) -> bool:
    return frm <= on and (to is None or on <= to)


def adjusted(rate: float, unit_qty: float, factors: list[float]) -> float:
    per = rate / (unit_qty or 1.0)
    for f in factors:
        per *= f
    return per


def _range(q: float, pct: float | None) -> tuple[float, float]:
    if pct is None:
        return q, q
    return max(q * (1 - pct / 100), 0.0), q * (1 + pct / 100)


def price_line(line: dict[str, Any], rates: list[dict[str, Any]],
               q_pct: float | None) -> dict[str, Any]:
    """line: code, description, unit, quantity, cost_category.
    rates: resolved rate dicts (primary first), each with unit and per_unit (adjusted)."""
    out = {**line, "rate": rates[0] if rates else None, "alternatives": rates[1:],
           "quantity_range": None, "rate_range": None, "amount": None, "flags": []}
    if line.get("quantity") is None:
        out["status"] = "no_quantity"
        out["flags"].append("BOQ has no quantity for this item")
        return out
    if not rates:
        out["status"] = "unpriced"
        out["flags"].append("no rate mapped: map a rate from a schedule or quotation")
        return out
    u = norm_unit(line["unit"])
    same = [r for r in rates if norm_unit(r["unit"]) == u]
    for r in rates:
        if r not in same:
            out["flags"].append(f"rate {r['code']} is per '{r['unit']}' but the BOQ item is "
                                f"per '{line['unit']}': not used")
    if not same or same[0] is not rates[0]:
        out["status"] = "unit_mismatch"
        return out
    q = float(line["quantity"])
    qlo, qhi = _range(q, q_pct)
    pers = [r["per_unit"] for r in same]
    lo, exp, hi = min(pers), same[0]["per_unit"], max(pers)
    out.update(status="priced", quantity_range=[qlo, qhi], rate_range=[lo, hi],
               amount={"low": round(qlo * lo, 2), "expected": round(q * exp, 2),
                       "high": round(qhi * hi, 2)})
    if q_pct is None:
        out["flags"].append("quantity range not supplied")
    for r in same:
        out["flags"].extend(f"{r['code']}: {f}" for f in r.get("flags", []))
    return out


def _zero() -> dict[str, float]:
    return dict.fromkeys(SCENARIOS, 0.0)


def _add(acc: dict, amt: dict) -> None:
    for s in SCENARIOS:
        acc[s] += amt[s]


def _r(d: dict) -> dict:
    return {k: round(v, 2) for k, v in d.items()}


def double_count_warnings(lines: list[dict]) -> list[str]:
    """A composite rate that already includes labour/machinery/transport next to separately
    priced lines of that category may count the same cost twice."""
    priced = {ln["cost_category"] for ln in lines if ln["status"] == "priced"}
    out = []
    for ln in lines:
        if ln["status"] != "priced":
            continue
        inc = set(ln["rate"].get("includes") or []) & priced - {ln["cost_category"]}
        if inc:
            out.append(f"{ln['code']}: rate {ln['rate']['code']} already includes "
                       f"{', '.join(sorted(inc))}, which are also priced separately — "
                       "possible double counting; an engineer must confirm")
    return out


def lifecycle(works: dict, land: dict, params: dict) -> dict[str, Any]:
    """Present value of capital plus annual and periodic costs over the design life.
    Maintenance is a % of works capital (incl. contingency) or a fixed annual amount."""
    p = {k: v["value"] for k, v in params.items()}
    need = [k for k in ("design_life_years", "discount_rate_pct") if k not in p]
    if "maintenance_pct_of_capital" not in p and "annual_maintenance_amount" not in p:
        need.append("maintenance_pct_of_capital or annual_maintenance_amount")
    if need:
        return {"status": "missing_input", "missing": need}
    n, r = int(p["design_life_years"]), p["discount_rate_pct"] / 100
    periodic = params.get("periodic_costs", {}).get("value") or []
    out: dict[str, Any] = {"status": "computed", "design_life_years": n,
                           "discount_rate_pct": p["discount_rate_pct"],
                           "maintenance_basis": "maintenance_pct_of_capital"
                           if "maintenance_pct_of_capital" in p else
                           "annual_maintenance_amount", "scenarios": {}, "series": {}}
    for s in SCENARIOS:
        cap = works[s] + land[s]
        annual = works[s] * p["maintenance_pct_of_capital"] / 100 \
            if "maintenance_pct_of_capital" in p else p["annual_maintenance_amount"]
        pv, undiscounted, cum, series = cap, cap, cap, [round(cap, 2)]
        for t in range(1, n + 1):
            yr = annual + sum((e["amount"] if e.get("amount") is not None
                               else works[s] * e["pct_of_capital"] / 100)
                              for e in periodic if t % int(e["every_years"]) == 0)
            disc = yr / (1 + r) ** t
            pv, undiscounted, cum = pv + disc, undiscounted + yr, cum + disc
            series.append(round(cum, 2))
        out["scenarios"][s] = {"capital": round(cap, 2), "annual_maintenance": round(annual, 2),
                               "present_value": round(pv, 2),
                               "undiscounted_total": round(undiscounted, 2)}
        out["series"][s] = series
    return out


def summarise(lines: list[dict], land_lines: list[dict], params: dict) -> dict[str, Any]:
    by_cat = {c: _zero() for c in COST_CATEGORIES}
    for ln in [*lines, *land_lines]:
        if ln["status"] == "priced":
            _add(by_cat[ln["cost_category"]], ln["amount"])
    direct = _zero()
    for c, v in by_cat.items():
        if c != "land":
            _add(direct, v)
    pct = params.get("contingency_pct", {}).get("value")
    cont = {s: direct[s] * pct / 100 for s in SCENARIOS} if pct is not None else _zero()
    works = {s: direct[s] + cont[s] for s in SCENARIOS}
    land = by_cat["land"]
    capital = {s: works[s] + land[s] for s in SCENARIOS}
    all_lines = [*lines, *land_lines]
    unpriced = [ln["code"] for ln in all_lines if ln["status"] != "priced"]
    flags = []
    if pct is None:
        flags.append("contingency not included: give contingency_pct with its source")
    if any(ln["status"] == "priced" and ln["rate_range"][0] == ln["rate_range"][1]
           for ln in all_lines):
        flags.append("lines with a single rate have no rate range: add alternative "
                     "rates (e.g. quotations) for a rate spread")
    return {"by_category": {c: _r(v) for c, v in by_cat.items() if any(v.values())},
            "direct_works": _r(direct), "contingency": _r(cont),
            "contingency_pct": pct, "works_capital": _r(works), "land": _r(land),
            "capital": _r(capital),
            "lifecycle": lifecycle(works, land, params),
            "completeness": {"lines": len(all_lines),
                             "priced": len(all_lines) - len(unpriced),
                             "unpriced_codes": unpriced},
            "double_counting": double_count_warnings(all_lines), "flags": flags}
