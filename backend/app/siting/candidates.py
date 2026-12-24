"""M11 candidate site generation logic (pure functions).

Candidates are SCREENING results. Every rule and weight below is a configurable planning
default, not a design criterion. The preliminary suitability indicator ranks candidates
against each other from the evidence available; it does not certify feasibility, safety
or land availability, which need field investigation and engineering assessment.
"""

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy.spatial import cKDTree

TYPE_CODES = {"check_dam": "CD", "percolation_tank": "PT", "farm_pond": "FP",
              "recharge_structure": "RS"}
METHOD = {"check_dam": "stream", "percolation_tank": "stream", "farm_pond": "area",
          "recharge_structure": "area"}

DEFAULT_RULES: dict[str, dict[str, Any]] = {
    "check_dam": {"orders": [1, 2, 3], "slope_pct": [0.5, 8.0], "optimal_slope_pct": [1.0, 5.0],
                  "upstream_area_km2": [0.3, 25.0], "excluded_landuse": ["built_up", "water"]},
    "percolation_tank": {"orders": [1, 2, 3], "slope_pct": [0.0, 3.0],
                         "optimal_slope_pct": [0.0, 1.5], "upstream_area_km2": [0.5, 20.0],
                         "min_recharge_index": 0.5, "min_infiltration_index": 0.5,
                         "excluded_landuse": ["built_up", "water"]},
    "farm_pond": {"slope_pct": [0.0, 5.0], "optimal_slope_pct": [0.0, 2.0],
                  "max_infiltration_index": 0.5, "min_stream_distance_m": 60.0,
                  "allowed_landuse": ["agriculture", "barren", "other"]},
    "recharge_structure": {"slope_pct": [0.0, 10.0], "optimal_slope_pct": [0.0, 4.0],
                           "min_recharge_index": 0.6, "min_gw_depth_m": 3.0,
                           "excluded_landuse": ["water"]},
}

DEFAULT_WEIGHTS: dict[str, dict[str, float]] = {
    "check_dam": {"slope": 0.25, "upstream_area": 0.2, "runoff": 0.2, "valley": 0.15,
                  "recharge": 0.2},
    "percolation_tank": {"recharge": 0.3, "infiltration": 0.25, "slope": 0.15,
                         "upstream_area": 0.15, "runoff": 0.15},
    "farm_pond": {"slope": 0.3, "low_infiltration": 0.3, "runoff": 0.25, "valley": 0.15},
    "recharge_structure": {"recharge": 0.4, "infiltration": 0.25, "gw_storage": 0.2,
                           "slope": 0.15},
}

DEFAULT_SEPARATION_M = {"check_dam": 300.0, "percolation_tank": 500.0, "farm_pond": 200.0,
                        "recharge_structure": 250.0}

NOTE = ("Preliminary screening indicator from available evidence. Not an engineering, "
        "safety or land-availability assessment; field verification is required.")


@dataclass
class Candidate:
    structure_type: str
    method: str
    x: float                       # project metric CRS
    y: float
    evidence: dict[str, Any] = field(default_factory=dict)
    factors: dict[str, float] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    score: float | None = None
    confidence: float | None = None
    key: str = ""                  # deterministic tie-breaker
    alternatives: list[dict[str, Any]] = field(default_factory=list)
    cluster: str | None = None


def slope_fit(s: float, bounds: list[float], optimum: list[float]) -> float:
    lo, hi = bounds
    olo, ohi = optimum
    if s < lo or s > hi:
        return 0.0
    if olo <= s <= ohi:
        return 1.0
    if s < olo:
        return (s - lo) / (olo - lo) if olo > lo else 1.0
    return (hi - s) / (hi - ohi) if hi > ohi else 1.0


def range_fit(v: float, bounds: list[float]) -> float:
    """1 at the geometric centre of [lo, hi], falling to 0 at the bounds (log scale)."""
    lo, hi = bounds
    if v < lo or v > hi:
        return 0.0
    if lo <= 0:
        return 1.0
    mid = math.sqrt(lo * hi)
    return max(0.0, 1 - abs(math.log(v / mid)) / math.log(hi / mid))


def score(c: Candidate, weights: dict[str, float]) -> None:
    """Weighted mean of available factors (0–1) → 0–100; confidence = share of the total
    weight whose evidence was available."""
    total = sum(weights.values())
    used = {k: v for k, v in c.factors.items()
            if k in weights and v is not None and np.isfinite(v)}
    w = sum(weights[k] for k in used)
    c.score = round(100 * sum(weights[k] * used[k] for k in used) / w, 1) if w else 0.0
    c.confidence = round(w / total, 3) if total else 0.0
    missing = sorted(set(weights) - set(used))
    c.evidence["indicator"] = {"weights": weights, "factors_used": {k: round(v, 4)
                                                                     for k, v in used.items()},
                               "factors_missing": missing, "note": NOTE}


def enforce_separation(cands: list[Candidate], min_sep: float, limit: int) -> tuple[
        list[Candidate], int]:
    """Greedy: best score first; drop any candidate closer than min_sep to a kept one."""
    order = sorted(cands, key=lambda c: (-(c.score or 0), c.key))
    kept: list[Candidate] = []
    pts = np.empty((0, 2))
    dropped = 0
    for c in order:
        if len(kept) >= limit:
            dropped += 1
            continue
        if len(pts) and np.min(np.hypot(pts[:, 0] - c.x, pts[:, 1] - c.y)) < min_sep:
            dropped += 1
            continue
        kept.append(c)
        pts = np.vstack([pts, [c.x, c.y]])
    return kept, dropped


def dedupe_across_types(cands: list[Candidate], distance: float) -> tuple[list[Candidate], int]:
    """Candidates of different types at (nearly) the same place: keep the higher score
    and record the others as alternatives."""
    order = sorted(cands, key=lambda c: (-(c.score or 0), c.key))
    if not order:
        return [], 0
    tree = cKDTree(np.array([[c.x, c.y] for c in order]))
    removed = set()
    for i, c in enumerate(order):
        if i in removed:
            continue
        for j in tree.query_ball_point([c.x, c.y], distance):
            if j > i and j not in removed and order[j].structure_type != c.structure_type:
                removed.add(j)
                c.alternatives.append({"structure_type": order[j].structure_type,
                                       "score": order[j].score})
    return [c for i, c in enumerate(order) if i not in removed], len(removed)


def cluster(cands: list[Candidate], distance: float) -> dict[str, list[int]]:
    """Single-linkage clusters: candidates within `distance` of each other share a code."""
    if not cands:
        return {}
    pts = np.array([[c.x, c.y] for c in cands])
    parent = list(range(len(cands)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in cKDTree(pts).query_pairs(distance):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[int, list[int]] = {}
    for i in range(len(cands)):
        groups.setdefault(find(i), []).append(i)
    out = {}
    for n, members in enumerate(sorted(groups.values(), key=lambda m: (-len(m), m[0])), 1):
        code = f"C-{n:03d}"
        out[code] = members
        for i in members:
            cands[i].cluster = code
    return out
