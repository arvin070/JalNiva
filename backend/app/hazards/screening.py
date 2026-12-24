"""M15 natural hazard screening for candidate sites.

Evidence types, strongest first:
- authorized_map: a hazard zone imported from a hazard map dataset (or entered by a
  project user) that intersects the site; a site outside every zone counts as evidence
  of lower hazard ONLY where the map's footprint covers the site.
- terrain_indicator: computed from the DEM and flow model (screening proxies).
- historical_record: computed from the project's rainfall observations.

RULE: when no evidence covers a hazard at a site, its category is "unknown" — never
"low". Thresholds are configurable screening defaults, not design criteria.
"""

from typing import Any

import numpy as np

CATEGORIES = ("low", "moderate", "high", "very_high")
RANK = {"unknown": -1, "not_applicable": -2, "low": 0, "moderate": 1, "high": 2, "very_high": 3}
HAZARDS = ("flood", "landslide", "soil_erosion", "drought", "extreme_rainfall",
           "coastal_salinity", "sedimentation", "downstream_exposure")
STORAGE = {"check_dam", "percolation_tank", "farm_pond"}
STREAM = {"check_dam", "percolation_tank"}

DEFAULTS: dict[str, Any] = {
    # height above the nearest stream cell (m): ≤ value → category
    "flood_height_above_stream_m": {"very_high": 0.5, "high": 1.5, "moderate": 3.0},
    "flood_stream_search_m": 500.0,
    "landslide_slope_deg": {"moderate": 15.0, "high": 25.0, "very_high": 35.0},
    "ls_factor": {"moderate": 1.0, "high": 5.0, "very_high": 15.0},
    "drought_cv": {"moderate": 0.2, "high": 0.3, "very_high": 0.4},
    # IMD daily rainfall classes (mm): heavy 64.5, very heavy 115.6, extremely heavy 204.5
    "extreme_rainfall_mm": {"moderate": 64.5, "high": 115.6, "very_high": 204.5},
    "extreme_rainfall_return_period": 25,
    "downstream_distance_m": 3000.0,
    "downstream_built_cells": {"moderate": 1, "high": 6},
    "map_types": {"flood": ["flood", "storm_surge"], "landslide": ["landslide"],
                  "coastal_salinity": ["salinity_intrusion", "storm_surge", "coastal_erosion"],
                  "drought": ["drought"], "soil_erosion": [], "extreme_rainfall": [],
                  "sedimentation": [], "downstream_exposure": []},
}

INVESTIGATIONS = {
    "flood": "Check flood marks, local flood history and design-flood levels at the site.",
    "landslide": "Geological/geotechnical slope-stability inspection of the site and abutments.",
    "soil_erosion": "Field erosion assessment; plan catchment treatment before storage works.",
    "drought": "Review long-term rainfall/groundwater records; plan for multi-year dry spells.",
    "extreme_rainfall": "Use station or IMD design-storm data for spillway and embankment design.",
    "coastal_salinity": "Measure groundwater salinity (EC) and check CRZ/coastal hazard maps.",
    "sedimentation": "Estimate sediment yield; plan silt traps and desilting.",
    "downstream_exposure": "Map downstream houses, roads and assets; assess failure consequences.",
}


def up_from(value: float, thresholds: dict[str, float]) -> str:
    """Category for 'higher value = more hazard' thresholds."""
    cat = "low"
    for c in ("moderate", "high", "very_high"):
        if c in thresholds and value >= thresholds[c]:
            cat = c
    return cat


def down_from(value: float, thresholds: dict[str, float]) -> str:
    """Category for 'lower value = more hazard' thresholds."""
    for c in ("very_high", "high", "moderate"):
        if c in thresholds and value <= thresholds[c]:
            return c
    return "low"


def ls_factor(acc_cells: np.ndarray, slope_rad: np.ndarray, cell_m: float) -> np.ndarray:
    """Topographic LS factor (Moore & Burch 1986): (As/22.13)^0.4 · (sin β/0.0896)^1.3,
    As = specific catchment area ≈ upstream cells × cell size (m)."""
    a_s = np.maximum(acc_cells, 1) * cell_m
    return (a_s / 22.13) ** 0.4 * (np.sin(slope_rad) / 0.0896) ** 1.3


def combine(entries: list[dict[str, Any]]) -> str:
    cats = [e["category"] for e in entries if e.get("category") in CATEGORIES]
    if not cats:
        return "unknown"
    return max(cats, key=lambda c: RANK[c])


def overall(hazards: dict[str, dict[str, Any]]) -> tuple[str, list[str], list[str]]:
    applicable = {k: v for k, v in hazards.items() if v["category"] != "not_applicable"}
    unknown = [k for k, v in applicable.items() if v["category"] == "unknown"]
    high = [k for k, v in applicable.items() if v["category"] in ("high", "very_high")]
    moderate = [k for k, v in applicable.items() if v["category"] == "moderate"]
    if high:
        status = "high_hazard_identified"
    elif unknown:
        status = "incomplete_unknown_hazards"
    elif moderate:
        status = "investigate_moderate_hazards"
    else:
        status = "no_high_hazard_found_in_available_data"
    unresolved = sorted(set(unknown + high + moderate), key=HAZARDS.index)
    return status, unresolved, [INVESTIGATIONS[h] for h in unresolved]


def rainfall_hazards(stats: dict[str, Any] | None, cfg: dict[str, Any]) -> dict[str, dict]:
    """Drought and extreme-rainfall evidence from one station's statistics (same for all
    sites using that station)."""
    out = {"drought": [], "extreme_rainfall": []}
    if not stats or not stats.get("available"):
        return out
    n = stats["annual"].get("n", 0)
    if n >= 10 and stats["annual"].get("cv") is not None:
        cv = stats["annual"]["cv"]
        p20, med = stats["annual"]["p20"], stats["annual"]["median"]
        out["drought"].append({"type": "historical_record", "category": up_from(
            cv, cfg["drought_cv"]), "detail": f"annual rainfall CV {cv} over {n} years; dry-year "
            f"(P20) total is {100 * p20 / med:.0f}% of the median"})
    g = stats.get("extremes", {})
    t = cfg["extreme_rainfall_return_period"]
    lvl = next((r for r in g.get("return_levels", []) if r["return_period_years"] == t), None)
    if g.get("available") and lvl:
        out["extreme_rainfall"].append({"type": "historical_record", "category": up_from(
            lvl["depth_mm"], cfg["extreme_rainfall_mm"]),
            "detail": f"{t}-year 1-day rainfall ≈ {lvl['depth_mm']} mm (Gumbel, {g['years']} "
                      f"years; 95% interval {lvl['approx_95pct_interval_mm']})"})
    elif stats["annual_max_1day"].get("n", 0) >= 3:
        mx = stats["annual_max_1day"]["max"]
        out["extreme_rainfall"].append({"type": "historical_record", "category": up_from(
            mx, cfg["extreme_rainfall_mm"]), "detail": f"largest observed 1-day rainfall {mx} mm "
            f"in {stats['annual_max_1day']['n']} complete years (record too short for a "
            "frequency fit; may understate the hazard)"})
    return out

