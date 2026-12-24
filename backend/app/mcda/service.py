"""M13 criteria, mandatory exclusions and the TOPSIS run over candidate sites.

Mandatory exclusions are evaluated first and kept apart: an excluded candidate is listed
with its reasons and never receives a weighted score.

Criterion values come from earlier modules (terrain fit, runoff, recharge, soil),
from later screening modules when they have run (environmental risk, land
feasibility), or from the caller with a stated source (accessibility, cost, community
benefit). Nothing is invented: a criterion without enough values is left out.
"""

from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.mcda import methods
from app.models.geo import CandidateSite
from app.services.site_params import latest_result

PROVISIONAL = ("PROVISIONAL default weights set by the system for illustration. They have "
               "not been agreed with stakeholders; replace them (directly or via AHP) "
               "before using rankings for decisions.")

# criterion → (direction, description, where values come from)
CRITERIA: dict[str, tuple[str, str, str]] = {
    "terrain": ("benefit", "Slope fitness for the structure type (0–1)", "M11 indicator"),
    "runoff": ("benefit", "Runoff depth in the selected scenario (mm)", "M09 via M11"),
    "recharge_potential": ("benefit", "Recharge potential index (0–1)", "M10 via M11"),
    "soil": ("benefit", "Soil fitness: low permeability for storage, high for recharge "
                        "(0–1)", "M10 via M11"),
    "accessibility": ("cost", "Distance or travel effort to the site (caller units)",
                      "caller-supplied"),
    "environmental_risk": ("cost", "Environmental screening risk (0–1)", "M16"),
    "land_feasibility": ("benefit", "Land availability feasibility (0–1)", "M17"),
    "estimated_cost": ("cost", "Estimated cost (caller units, e.g. ₹ lakh)", "caller-supplied"),
    "community_benefit": ("benefit", "Expected beneficiaries or benefit index",
                          "caller-supplied"),
}
DEFAULT_WEIGHTS = {"terrain": 0.15, "runoff": 0.15, "recharge_potential": 0.15, "soil": 0.10,
                   "accessibility": 0.08, "environmental_risk": 0.10,
                   "land_feasibility": 0.10, "estimated_cost": 0.07,
                   "community_benefit": 0.10}
STORAGE_TYPES = {"check_dam", "farm_pond"}


def criterion_values(db: Session, c: CandidateSite) -> dict[str, tuple[float | None, str]]:
    ev, f = c.rationale or {}, (c.indicators or {}).get("factors") or {}
    soil = f.get("low_infiltration") if c.structure_type in STORAGE_TYPES else f.get(
        "infiltration")
    env = latest_result(db, c.project_id, "environmental_screening", c.id)
    land = latest_result(db, c.project_id, "land_analysis", c.id)
    return {
        "terrain": (f.get("slope"), "M11 slope fitness"),
        "runoff": (ev.get("runoff_mm"), "M09 runoff via M11 evidence"),
        "recharge_potential": (ev.get("recharge"), "M10 recharge index via M11"),
        "soil": (soil, "M10 infiltration suitability via M11"),
        "environmental_risk": ((env or {}).get("risk_score"),
                               f"M16 result {(env or {}).get('_result_id')}"),
        "land_feasibility": ((land or {}).get("land_feasibility"),
                             f"M17 result {(land or {}).get('_result_id')}"),
        "accessibility": (None, ""), "estimated_cost": (None, ""),
        "community_benefit": (None, ""),
    }


def exclusions(db: Session, c: CandidateSite, cfg: dict[str, Any]) -> list[str]:
    reasons = []
    if str(c.id) in set(cfg.get("exclude_candidate_ids", [])):
        reasons.append(f"Excluded by user: {cfg.get('exclude_reason', 'no reason given')}")
    if cfg.get("use_recommendations", True):
        rec = latest_result(db, c.project_id, "structure_recommendation", c.id)
        if rec:
            a = next((x for x in rec.get("alternatives", [])
                      if x["structure"] == c.structure_type), None)
            if a and a["status"] == "not_suitable":
                ids = [r["id"] for r in a["rejection_explanations"]]
                reasons.append(f"M12: {c.structure_type} not suitable ({', '.join(ids)})")
    hz = latest_result(db, c.project_id, "hazard_screening", c.id)
    if hz:
        for name, h in (hz.get("hazards") or {}).items():
            if h.get("category") in cfg.get("hazard_exclude_categories", ["very_high"]):
                reasons.append(f"M15: {name} hazard {h['category']}")
    env = latest_result(db, c.project_id, "environmental_screening", c.id)
    if env and env.get("blocking"):
        reasons.append("M16: " + "; ".join(env.get("blocking_reasons") or ["blocking review"]))
    land = latest_result(db, c.project_id, "land_analysis", c.id)
    if land and land.get("land_status") in cfg.get("land_exclude_status", ["disputed"]):
        reasons.append(f"M17: land status {land['land_status']}")
    return reasons


def run(db: Session, cands: list[CandidateSite], *, weights: dict[str, float],
        user_values: dict[str, dict[str, float]], user_sources: dict[str, str],
        normalization: str, min_coverage: float, sensitivity_pct: float,
        exclusion_cfg: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(weights) - set(CRITERIA))
    if unknown:
        raise ValidationAppError(f"Unknown criteria {unknown}",
                                 details={"criteria": list(CRITERIA)})
    for crit in {k for v in user_values.values() for k in v}:
        if crit not in CRITERIA:
            raise ValidationAppError(f"Unknown criterion '{crit}' in criterion_values")
        if not user_sources.get(crit):
            raise ValidationAppError(f"criterion_sources['{crit}'] is required for supplied values")

    excluded, eligible = [], []
    for c in cands:
        why = exclusions(db, c, exclusion_cfg)
        (excluded if why else eligible).append((c, why))
    excluded_out = [{"candidate_id": str(c.id), "candidate_code": c.candidate_code,
                     "structure_type": c.structure_type, "reasons": why} for c, why in excluded]
    if not eligible:
        return {"ranking": [], "excluded": excluded_out, "criteria_used": [],
                "warnings": ["Every candidate is excluded by mandatory rules"]}

    table: dict[str, list] = {k: [] for k in weights}
    sources: dict[str, set] = {k: set() for k in weights}
    for c, _ in eligible:
        auto = criterion_values(db, c)
        given = user_values.get(str(c.id), {})
        for k in weights:
            if k in given:
                table[k].append(float(given[k]))
                sources[k].add(f"caller: {user_sources[k]}")
            else:
                v, s = auto[k]
                table[k].append(None if v is None else float(v))
                if v is not None:
                    sources[k].add(s)
    used, dropped, filled = [], {}, {}
    for k, vals in table.items():
        cov = sum(v is not None for v in vals) / len(vals)
        if weights[k] <= 0:
            continue
        if cov < min_coverage:
            dropped[k] = round(cov, 3)
            continue
        if cov < 1:
            worst = (min if CRITERIA[k][0] == "benefit" else max)(v for v in vals if v is not None)
            filled[k] = [i for i, v in enumerate(vals) if v is None]
            table[k] = [worst if v is None else v for v in vals]
        used.append(k)
    if not used:
        raise ValidationAppError("No criterion has enough values", details={"coverage": dropped})
    w = methods.normalise_weights({k: weights[k] for k in used})
    names = list(w)
    x = np.array([[table[k][i] for k in names] for i in range(len(eligible))])
    wv = np.array([w[k] for k in names])
    benefit = np.array([CRITERIA[k][0] == "benefit" for k in names])
    res = methods.topsis(x, wv, benefit, normalization)
    scores = 100 * res["closeness"]
    rk = methods.ranks(scores)
    sens = methods.sensitivity(x, wv, benefit, names, normalization, sensitivity_pct) \
        if len(eligible) > 1 else {"cases": [], "max_rank_shift_per_alternative": [0]}
    ranking = []
    for i, (c, _) in enumerate(eligible):
        ranking.append({
            "candidate_id": str(c.id), "candidate_code": c.candidate_code,
            "structure_type": c.structure_type, "rank": int(rk[i]),
            "score": round(float(scores[i]), 2),
            "weighted_sum_score": round(float(res["contributions"][i].sum()), 2),
            "contributions": {k: round(float(res["contributions"][i][j]), 2)
                              for j, k in enumerate(names)},
            "values": {k: table[k][i] for k in names},
            "filled_with_worst": [k for k in names if i in filled.get(k, [])],
            "max_rank_shift_in_sensitivity": int(sens["max_rank_shift_per_alternative"][i]),
        })
    ranking.sort(key=lambda r: (r["rank"], r["candidate_code"] or ""))
    warnings = []
    if dropped:
        warnings.append(f"Criteria left out for low coverage (< {min_coverage:.0%}): "
                        f"{dropped}")
    if filled:
        warnings.append("Missing values were filled with the worst observed value: "
                        + ", ".join(f"{k} ({len(v)})" for k, v in filled.items()))
    return {"ranking": ranking, "excluded": excluded_out,
            "criteria_used": [{"criterion": k, "direction": CRITERIA[k][0],
                               "weight": round(w[k], 4), "description": CRITERIA[k][1],
                               "sources": sorted(sources[k])} for k in names],
            "criteria_dropped": dropped, "normalization": normalization,
            "sensitivity": sens, "warnings": warnings,
            "method": "TOPSIS closeness × 100; contributions are weighted min–max positions"}
