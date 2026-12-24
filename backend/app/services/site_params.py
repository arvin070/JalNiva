"""Parameters of a candidate site, drawn from M11 evidence and later module results.

Each value carries its provenance. Engineers can supply field-measured values that take
precedence; their source must be stated.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult

ON_STREAM_DISTANCE_M = 30.0


def latest_result(db: Session, project_id, kind: str, candidate_id) -> dict | None:
    """Newest stored result of `kind` that covers this candidate."""
    for r in db.scalars(select(AnalysisResult).where(
            AnalysisResult.project_id == project_id, AnalysisResult.kind == kind)
            .order_by(AnalysisResult.created_at.desc()).limit(20)):
        item = (r.result.get("candidates") or {}).get(str(candidate_id))
        if item is not None:
            return {**item, "_result_id": str(r.id)}
    return None


def candidate_params(db: Session, c: CandidateSite,
                     overrides: dict[str, Any] | None = None) -> tuple[dict, dict]:
    ev = c.rationale or {}
    p: dict[str, Any] = {}
    src: dict[str, str] = {}

    def put(key, value, source):
        if value is not None:
            p[key] = value
            src[key] = source

    if c.method == "stream":
        put("on_stream", True, "M11 stream-based candidate")
    elif ev.get("distance_to_stream_m") is not None:
        put("on_stream", ev["distance_to_stream_m"] < ON_STREAM_DISTANCE_M,
            f"M11 distance to stream ({ev['distance_to_stream_m']} m)")
    for key, evkey in (("stream_order", "stream_order"),
                       ("channel_slope_pct", "channel_slope_pct"),
                       ("terrain_slope_pct", "terrain_slope_pct"),
                       ("upstream_area_km2", "upstream_area_km2"),
                       ("infiltration_index", "infiltration"), ("recharge_index", "recharge"),
                       ("gw_depth_m", "gw_depth"), ("runoff_mm", "runoff_mm"),
                       ("landuse", "landuse"), ("soil_hsg", "soil_hsg")):
        put(key, ev.get(evkey), f"M11 evidence ({evkey})")
    land = latest_result(db, c.project_id, "land_analysis", c.id)
    if land and land.get("land_status"):
        put("land_status", land["land_status"], f"M17 result {land['_result_id']}")
    # M35: values from an officer-accepted field visit replace modelled evidence
    from app.field.service import field_params
    fp, fsrc = field_params(db, c)
    for k, v in fp.items():
        put(k, v, fsrc[k])
    if overrides:
        source = overrides.get("_source")
        if not source:
            raise ValidationAppError("site_parameters need a '_source' (who measured, how)")
        for k, v in overrides.items():
            if k != "_source":
                put(k, v, f"engineer-supplied: {source}")
    return p, src
