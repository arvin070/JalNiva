"""M10 soil and groundwater analysis (pure functions).

All indices here rank RELATIVE potential between places. None of them is a recharge
volume, and surface-runoff availability (M09) is not groundwater recharge.

- Interpolation: inverse distance weighting (IDW). Only run when enough observations
  exist; validated by leave-one-out cross-validation; cells farther than `max_distance`
  from any observation get no estimate.
- Vulnerability: partial DRASTIC (Aller et al., 1987, US EPA/600/2-87/035) with the
  parameters available here — Depth to water (D, weight 5), Soil media (S, 2) and
  Topography (T, 1). Recharge (R), Aquifer media (A), Impact of vadose zone (I) and
  hydraulic Conductivity (C) are not included unless supplied, and the index is
  normalised to the parameters used.
"""

import math
from collections import defaultdict
from datetime import date
from typing import Any

import numpy as np
from scipy.spatial import ConvexHull

HSG_SCORE = {"A": 1.0, "B": 0.75, "C": 0.4, "D": 0.1}  # infiltration capacity ranking

# DRASTIC ratings (Aller et al. 1987). Depth ranges converted from feet to metres.
DEPTH_RATINGS = [(1.5, 10), (4.6, 9), (9.1, 7), (15.2, 5), (22.9, 3), (30.5, 2), (math.inf, 1)]
SLOPE_RATINGS = [(2, 10), (6, 9), (12, 5), (18, 3), (math.inf, 1)]
SOIL_MEDIA = [("thin", 10), ("absent", 10), ("gravel", 10), ("sandy loam", 6),
              ("silty loam", 4), ("silt loam", 4), ("clay loam", 3), ("nonshrinking clay", 1),
              ("non-shrinking clay", 1), ("shrinking clay", 7), ("aggregated clay", 7),
              ("peat", 8), ("muck", 2), ("loam", 5), ("sand", 9)]
DRASTIC_WEIGHTS = {"D": 5, "S": 2, "T": 1}


def depth_rating(depth_m: np.ndarray) -> np.ndarray:
    out = np.full(depth_m.shape, np.nan)
    lower = -np.inf
    for upper, r in DEPTH_RATINGS:
        out[(depth_m > lower) & (depth_m <= upper)] = r
        lower = upper
    out[depth_m <= 0] = 10
    return np.where(np.isfinite(depth_m), out, np.nan)


def slope_rating(slope_pct: np.ndarray) -> np.ndarray:
    out = np.full(slope_pct.shape, np.nan)
    lower = -np.inf
    for upper, r in SLOPE_RATINGS:
        out[(slope_pct > lower) & (slope_pct <= upper)] = r
        lower = upper
    return np.where(np.isfinite(slope_pct), out, np.nan)


def soil_media_rating(texture: str | None) -> int | None:
    """DRASTIC soil-media rating from a texture description; None when the texture is not
    in the DRASTIC table (e.g. laterite, or 'clay' without shrink/swell information)."""
    if not texture:
        return None
    t = texture.strip().lower().replace("_", " ")
    for key, rating in SOIL_MEDIA:
        if key in t:
            return rating
    return None


def slope_score(slope_pct: np.ndarray, zero_at_pct: float = 20.0) -> np.ndarray:
    """1 on flat ground falling linearly to 0 at `zero_at_pct` (steeper ground sheds
    water before it can infiltrate)."""
    return np.clip(1 - slope_pct / zero_at_pct, 0, 1)


def permeability_score(mm_h: np.ndarray, lo: float = 1.0, hi: float = 100.0) -> np.ndarray:
    """Log-scaled 0–1 between `lo` and `hi` mm/h."""
    with np.errstate(divide="ignore", invalid="ignore"):
        s = (np.log10(np.clip(mm_h, lo, hi)) - math.log10(lo)) / (math.log10(hi) - math.log10(lo))
    return np.where(np.isfinite(mm_h) & (mm_h > 0), s, np.nan)


def depth_storage_score(depth_m: np.ndarray, shallow: float = 3.0, deep: float = 8.0
                        ) -> np.ndarray:
    """Room in the unsaturated zone: shallow water tables (< `shallow` m) leave little space
    to store recharge; ≥ `deep` m scores highest. A planning heuristic, adjust locally."""
    s = np.where(depth_m < shallow, 0.2, np.where(depth_m < deep, 0.6, 1.0))
    return np.where(np.isfinite(depth_m), s, np.nan)


def weighted_overlay(factors: dict[str, np.ndarray | None], weights: dict[str, float]
                     ) -> tuple[np.ndarray, dict[str, Any]]:
    """Weighted mean of 0–1 factor grids. Missing factors are left out and the remaining
    weights renormalised per cell; the share of weight available is returned."""
    used = {k: v for k, v in factors.items() if v is not None and weights.get(k, 0) > 0}
    if not used:
        raise ValueError("no factors available")
    shape = next(iter(used.values())).shape
    num, den = np.zeros(shape), np.zeros(shape)
    for k, grid in used.items():
        ok = np.isfinite(grid)
        num += np.where(ok, grid * weights[k], 0)
        den += np.where(ok, weights[k], 0)
    total = sum(weights[k] for k in weights if k in factors)
    with np.errstate(invalid="ignore", divide="ignore"):
        idx = np.where(den > 0, num / den, np.nan)
    return idx, {"used": sorted(used), "missing": sorted(set(factors) - set(used)),
                 "weight_coverage": np.where(den > 0, den / total, 0.0)}


CLASS_BREAKS = (0.2, 0.4, 0.6, 0.8)
CLASS_NAMES = ("very_low", "low", "moderate", "high", "very_high")


def classify(index: np.ndarray) -> np.ndarray:
    return np.where(np.isfinite(index), np.digitize(index, CLASS_BREAKS) + 1, 0).astype("uint8")


# ---- interpolation ----------------------------------------------------------------------


def idw(px: np.ndarray, py: np.ndarray, pv: np.ndarray, gx: np.ndarray, gy: np.ndarray,
        power: float = 2.0, max_distance: float = math.inf, chunk: int = 200_000
        ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """IDW at grid cell centres (flattened gx, gy). Returns (estimate, weighted spread of
    neighbour values, distance to nearest observation)."""
    est = np.full(gx.size, np.nan)
    spread = np.full(gx.size, np.nan)
    nearest = np.empty(gx.size)
    for s in range(0, gx.size, chunk):
        dx = gx[s:s + chunk, None] - px[None, :]
        dy = gy[s:s + chunk, None] - py[None, :]
        d = np.hypot(dx, dy)
        nd = d.min(axis=1)
        nearest[s:s + chunk] = nd
        exact = d < 1e-9
        w = 1.0 / np.where(exact, 1.0, d) ** power
        w = np.where(exact.any(axis=1)[:, None], exact.astype(float), w)
        e = (w * pv).sum(axis=1) / w.sum(axis=1)
        var = (w * (pv - e[:, None]) ** 2).sum(axis=1) / w.sum(axis=1)
        ok = nd <= max_distance
        est[s:s + chunk] = np.where(ok, e, np.nan)
        spread[s:s + chunk] = np.where(ok, np.sqrt(var), np.nan)
    return est, spread, nearest


def leave_one_out(px, py, pv, power: float = 2.0) -> dict[str, Any]:
    n = len(pv)
    errors = []
    for i in range(n):
        keep = np.arange(n) != i
        e, _, _ = idw(px[keep], py[keep], pv[keep], px[i:i + 1], py[i:i + 1], power)
        errors.append(float(e[0] - pv[i]))
    err = np.array(errors)
    return {"n": n, "rmse": round(float(np.sqrt(np.mean(err ** 2))), 3),
            "mae": round(float(np.mean(np.abs(err))), 3), "bias": round(float(np.mean(err)), 3),
            "max_abs_error": round(float(np.max(np.abs(err))), 3),
            "method": "leave-one-out cross-validation"}


def sufficient(px: np.ndarray, py: np.ndarray, min_points: int, aoi_area_m2: float
               ) -> tuple[bool, str]:
    n = len({(round(x, 1), round(y, 1)) for x, y in zip(px, py, strict=True)})
    if n < min_points:
        return False, f"{n} distinct observation locations; at least {min_points} are needed"
    if n >= 3:
        try:
            hull = ConvexHull(np.column_stack([px, py])).volume  # area in 2-D
        except Exception:
            hull = 0.0
        if aoi_area_m2 and hull / aoi_area_m2 < 0.05:
            return False, ("observations are clustered (their convex hull covers under 5% of "
                           "the area)")
    return True, f"{n} distinct observation locations"


# ---- seasonal groundwater records ------------------------------------------------------


def well_seasons(records: list[tuple[date, float]], pre: tuple[int, ...], post: tuple[int, ...]
                 ) -> dict[str, Any]:
    """Pre- and post-monsoon mean depth per year, fluctuation (pre − post; positive =
    water table rose after the monsoon) and the trend of pre-monsoon depth."""
    by_year: dict[int, dict[str, list[float]]] = defaultdict(lambda: {"pre": [], "post": []})
    for d, v in records:
        if d.month in pre:
            by_year[d.year]["pre"].append(v)
        if d.month in post:
            by_year[d.year]["post"].append(v)
    years = []
    for y in sorted(by_year):
        pr = by_year[y]["pre"]
        po = by_year[y]["post"]
        rec = {"year": y, "pre_monsoon_m": round(float(np.mean(pr)), 3) if pr else None,
               "post_monsoon_m": round(float(np.mean(po)), 3) if po else None}
        rec["fluctuation_m"] = round(rec["pre_monsoon_m"] - rec["post_monsoon_m"], 3) \
            if pr and po else None
        years.append(rec)
    pts = [(r["year"], r["pre_monsoon_m"]) for r in years if r["pre_monsoon_m"] is not None]
    trend = None
    if len(pts) >= 5:
        x, yv = np.array([p[0] for p in pts], float), np.array([p[1] for p in pts], float)
        slope = float(np.polyfit(x, yv, 1)[0])
        trend = {"pre_monsoon_depth_change_m_per_year": round(slope, 3),
                 "direction": "deepening" if slope > 0 else "rising", "years": len(pts)}
    missing = [r["year"] for r in years if r["pre_monsoon_m"] is None or
               r["post_monsoon_m"] is None]
    return {"years": years, "trend": trend, "years_missing_a_season": missing,
            "records": len(records)}
