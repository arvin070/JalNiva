"""Deterministic dataset quality score (0–100) with a per-component explanation.

The score summarises the metadata recorded for a dataset version. It ranks inputs for
fitness-for-use; it is not a certification of accuracy.
"""

from typing import Any

# Weights sum to 1.
WEIGHTS = {
    "completeness": 0.30,
    "spatial_reference": 0.15,
    "resolution": 0.15,
    "positional_accuracy": 0.10,
    "stated_confidence": 0.15,
    "quality_flags": 0.15,
}

# Resolution (metres) at which a raster of this kind scores 1.0, and the coarsest that
# still scores above zero. Planning-scale defaults; documented in ARCHITECTURE.md.
RESOLUTION_TARGETS = {
    "dem": (30.0, 250.0), "satellite_imagery": (10.0, 100.0), "lulc": (10.0, 300.0),
    "soil": (30.0, 1000.0), "rainfall": (5000.0, 50000.0),
}

SEVERE_FLAGS = ("crs_missing", "extent_out_of_range", "no_features",
                "dem_values_outside_plausible_range", "unexpected_geometry_type")
MINOR_FLAGS = ("crs_missing_assumed_wgs84", "nodata_undefined", "shapefile_prj_missing",
               "invalid_", "fill_values_dropped", "footprint_padded")


def _grade(score: float) -> str:
    return "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 55 else \
        "D" if score >= 40 else "E"


def score_version(v: dict[str, Any], kind: str, aoi_coverage: float | None = None
                  ) -> dict[str, Any]:
    """`v` is a serialised DatasetVersion (see services.datasets.version_out)."""
    comps: dict[str, dict[str, Any]] = {}

    c = v.get("completeness_pct")
    if aoi_coverage is not None:
        comps["completeness"] = {"value": round(aoi_coverage, 4),
                                 "why": f"{aoi_coverage:.1%} of the area of interest has data"}
    elif c is not None:
        comps["completeness"] = {"value": round(c / 100, 4), "why": f"{c}% complete"}
    else:
        comps["completeness"] = {"value": 0.5, "why": "completeness not measured"}

    crs, flags = v.get("source_crs") or "", v.get("quality_flags") or []
    if not crs or "crs_missing" in flags:
        sr = (0.0, "no coordinate reference system")
    elif "assumed" in crs:
        sr = (0.5, "coordinate reference system was assumed")
    else:
        sr = (1.0, f"CRS {crs}")
    comps["spatial_reference"] = {"value": sr[0], "why": sr[1]}

    res = v.get("resolution_m")
    if kind in RESOLUTION_TARGETS and res:
        good, worst = RESOLUTION_TARGETS[kind]
        val = 1.0 if res <= good else max(0.0, 1 - (res - good) / (worst - good))
        comps["resolution"] = {"value": round(val, 4),
                               "why": f"{res} m vs {good} m target for {kind}"}
    else:
        comps["resolution"] = {"value": 1.0 if kind not in RESOLUTION_TARGETS else 0.5,
                               "why": "not applicable" if kind not in RESOLUTION_TARGETS
                               else "resolution unknown"}

    acc = v.get("positional_accuracy_m")
    if acc is None:
        comps["positional_accuracy"] = {"value": 0.3, "why": "positional accuracy not stated"}
    else:
        ref = res or 30.0
        val = 1.0 if acc <= ref else max(0.2, ref / acc)
        comps["positional_accuracy"] = {"value": round(val, 4),
                                        "why": f"stated ±{acc} m (reference {ref} m)"}

    conf = v.get("confidence")
    comps["stated_confidence"] = {
        "value": conf if conf is not None else 0.5,
        "why": f"stated confidence {conf}" if conf is not None else "no confidence stated"}

    severe = [f for f in flags if any(f.startswith(s) for s in SEVERE_FLAGS)]
    minor = [f for f in flags if any(f.startswith(s) for s in MINOR_FLAGS)]
    penalty = min(1.0, 0.4 * len(severe) + 0.1 * len(minor))
    comps["quality_flags"] = {"value": round(1 - penalty, 4),
                              "why": f"{len(severe)} severe, {len(minor)} minor flags",
                              "flags": severe + minor}

    for name, comp in comps.items():
        comp["weight"] = WEIGHTS[name]
        comp["contribution"] = round(100 * WEIGHTS[name] * comp["value"], 2)
    score = round(sum(c["contribution"] for c in comps.values()), 1)
    return {"score": score, "grade": _grade(score), "components": comps,
            "demonstration_data": "demonstration_data" in flags,
            "note": "Fitness-for-use ranking from recorded metadata; not a certification."}
