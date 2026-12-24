"""M14 feature engineering from Modules 06–13 (and 15–17 when they have run)."""

from typing import Any

import numpy as np
from geoalchemy2.shape import to_shape
from pyproj import Transformer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.services.site_params import latest_result

STRUCTURES = ("check_dam", "percolation_tank", "farm_pond", "recharge_structure")
M12_CODE = {"suitable": 3, "conditionally_suitable": 2, "insufficient_data": 1,
            "not_suitable": 0}

FEATURES = [
    "m11_indicator", "m11_confidence", "slope_fitness", "terrain_slope_pct",
    "channel_slope_pct", "stream_order", "upstream_area_km2", "distance_to_stream_m",
    "elevation_m", "runoff_mm", "recharge_index", "infiltration_index", "gw_depth_m",
    "valley", "m12_status", "m13_score", "hazards_high", "hazards_unknown",
    "environmental_risk", "land_feasibility",
    *[f"type_{s}" for s in STRUCTURES],
]
CORE = ["slope_fitness", "runoff_mm", "recharge_index", "infiltration_index", "gw_depth_m",
        "upstream_area_km2", "m13_score", "environmental_risk", "land_feasibility",
        "hazards_unknown"]


def _mcda_score(db, c):
    for r in db.scalars(select(AnalysisResult).where(
            AnalysisResult.project_id == c.project_id, AnalysisResult.kind == "mcda")
            .order_by(AnalysisResult.created_at.desc()).limit(20)):
        for row in r.result.get("ranking", []):
            if row["candidate_id"] == str(c.id):
                return row["score"], str(r.id)
    return None, None


def features_for(db: Session, c: CandidateSite) -> tuple[dict[str, float], dict[str, Any]]:
    ev, f = c.rationale or {}, (c.indicators or {}).get("factors") or {}
    rec = latest_result(db, c.project_id, "structure_recommendation", c.id)
    hz = latest_result(db, c.project_id, "hazard_screening", c.id)
    env = latest_result(db, c.project_id, "environmental_screening", c.id)
    land = latest_result(db, c.project_id, "land_analysis", c.id)
    m13, m13_id = _mcda_score(db, c)
    m12 = None
    if rec:
        a = next((x for x in rec["alternatives"] if x["structure"] == c.structure_type), None)
        m12 = M12_CODE.get(a["status"]) if a else None
    hazards = (hz or {}).get("hazards") or {}
    row = {
        "m11_indicator": c.suitability_score, "m11_confidence": c.confidence,
        "slope_fitness": f.get("slope"), "terrain_slope_pct": ev.get("terrain_slope_pct"),
        "channel_slope_pct": ev.get("channel_slope_pct"), "stream_order": ev.get("stream_order"),
        "upstream_area_km2": ev.get("upstream_area_km2"),
        "distance_to_stream_m": ev.get("distance_to_stream_m"),
        "elevation_m": ev.get("elevation_m", c.elevation_m), "runoff_mm": ev.get("runoff_mm"),
        "recharge_index": ev.get("recharge"), "infiltration_index": ev.get("infiltration"),
        "gw_depth_m": ev.get("gw_depth"), "valley": ev.get("valley"), "m12_status": m12,
        "m13_score": m13,
        "hazards_high": sum(1 for h in hazards.values() if h.get("category") in
                            ("high", "very_high")) if hz else None,
        "hazards_unknown": sum(1 for h in hazards.values() if h.get("category") == "unknown")
        if hz else None,
        "environmental_risk": (env or {}).get("risk_score"),
        "land_feasibility": (land or {}).get("land_feasibility"),
        **{f"type_{s}": float(c.structure_type == s) for s in STRUCTURES},
    }
    row = {k: (float(v) if v is not None else np.nan) for k, v in row.items()}
    sources = {"m12": (rec or {}).get("_result_id"), "m13": m13_id,
               "m15": (hz or {}).get("_result_id"), "m16": (env or {}).get("_result_id"),
               "m17": (land or {}).get("_result_id")}
    return row, sources


def completeness(row: dict[str, float]) -> float:
    return round(sum(np.isfinite(row[k]) for k in CORE) / len(CORE), 3)


def matrix(rows: list[dict[str, float]]) -> np.ndarray:
    return np.array([[r[k] for k in FEATURES] for r in rows], dtype=float)


def xy_metric(c: CandidateSite) -> tuple[float, float]:
    p = to_shape(c.geom)
    return Transformer.from_crs(4326, 32643, always_xy=True).transform(p.x, p.y)
