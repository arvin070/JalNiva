"""M21 water storage and recharge estimation (pure functions on a DEM window).

Terms, kept separate in every result:
- gross storage     volume of DEM cells below the full supply level (FSL), connected to the
                    site and upstream of it;
- usable storage    gross storage above the dead-storage level (only when that level is
                    supplied; otherwise not determined);
- available runoff  catchment runoff for a scenario (M09 depth × site catchment area);
- estimated recharge  percolation from the stored water in a seasonal water balance (only
                    when a percolation rate is supplied with its source).
"""

from typing import Any

import numpy as np
from scipy import ndimage

DEPTH_BINS_M = (0.0, 0.5, 1.0, 2.0, 3.0, 5.0, float("inf"))
MIN_CELLS = 10  # fewer inundated cells than this: terrain resolution is too coarse


def ponded(win: np.ndarray, up: np.ndarray, site: tuple[int, int], level: float
           ) -> np.ndarray:
    """Cells at or below `level`, upstream of the site, connected to the site cell."""
    mask = np.isfinite(win) & (win <= level) & up
    mask[site] = True
    lab, _ = ndimage.label(mask, structure=np.ones((3, 3)))
    return lab == lab[site]


def eav_curve(win: np.ndarray, up: np.ndarray, site: tuple[int, int], bed: float,
              max_height: float, cell_area: float, steps: int = 20) -> list[dict[str, float]]:
    """Elevation–area–volume table from the bed to bed + max_height (DEM datum)."""
    rows = []
    for i in range(steps + 1):
        h = max_height * i / steps
        lvl = bed + h
        m = ponded(win, up, site, lvl)
        depth = np.where(m, np.maximum(lvl - win, 0), 0.0)
        rows.append({"height_above_bed_m": round(h, 3), "level_dem_m": round(lvl, 3),
                     "area_m2": round(float(m.sum()) * cell_area, 1) if h > 0 else 0.0,
                     "volume_m3": round(float(np.nansum(depth)) * cell_area, 1)})
    return rows


def at_level(win, up, site, level, cell_area) -> dict[str, Any]:
    m = ponded(win, up, site, level)
    d = np.where(m, np.maximum(level - win, 0), np.nan)
    vals = d[m]
    dist = []
    for lo, hi in zip(DEPTH_BINS_M, DEPTH_BINS_M[1:], strict=False):
        n = int(((vals > lo) & (vals <= hi)).sum()) if lo > 0 else int((vals <= hi).sum())
        dist.append({"depth_m": f"{lo:g}–{hi:g}" if hi != float("inf") else f">{lo:g}",
                     "area_m2": round(n * cell_area, 1)})
    edge = bool(m[0, :].any() or m[-1, :].any() or m[:, 0].any() or m[:, -1].any())
    return {"mask": m, "cells": int(m.sum()), "area_m2": round(float(m.sum()) * cell_area, 1),
            "volume_m3": round(float(np.nansum(np.where(m, d, 0))) * cell_area, 1),
            "mean_depth_m": round(float(np.nanmean(vals)), 3) if vals.size else 0.0,
            "max_depth_m": round(float(np.nanmax(vals)), 3) if vals.size else 0.0,
            "depth_distribution": dist, "reached_search_limit": edge}


def interp(curve: list[dict], key_in: str, key_out: str, x: float) -> float:
    xs = [r[key_in] for r in curve]
    ys = [r[key_out] for r in curve]
    return float(np.interp(x, xs, ys))


def water_balance(curve: list[dict], gross_m3: float, dead_m3: float,
                  monthly_inflow_m3: dict[int, float], evap_mm_day: dict[int, float] | None,
                  perc_mm_day: float | None, months: list[int],
                  days_in_month: dict[int, int]) -> dict[str, Any]:
    """Daily bucket over the given months: inflow, spill above gross storage, then
    evaporation and percolation on the wetted area (from the EAV curve) while water is
    present. Withdrawals are not modelled; usable storage is reported at month ends."""
    s = 0.0
    tot = {"inflow_m3": 0.0, "spill_m3": 0.0, "evaporation_m3": 0.0, "recharge_m3": 0.0}
    series = []
    for mth in months:
        nd = days_in_month[mth]
        q_day = monthly_inflow_m3.get(mth, 0.0) / nd
        e = (evap_mm_day or {}).get(mth)
        for _ in range(nd):
            s += q_day
            tot["inflow_m3"] += q_day
            if s > gross_m3:
                tot["spill_m3"] += s - gross_m3
                s = gross_m3
            area = interp(curve, "volume_m3", "area_m2", s)
            ev = min(s, area * (e or 0.0) / 1000.0)
            s -= ev
            tot["evaporation_m3"] += ev
            if perc_mm_day:
                area = interp(curve, "volume_m3", "area_m2", s)
                pc = min(s, area * perc_mm_day / 1000.0)
                s -= pc
                tot["recharge_m3"] += pc
        series.append({"month": mth, "end_storage_m3": round(s, 1),
                       "end_usable_m3": round(max(0.0, s - dead_m3), 1),
                       "end_area_m2": round(interp(curve, "volume_m3", "area_m2", s), 1)})
    out = {k: round(v, 1) for k, v in tot.items()}
    out["end_storage_m3"] = round(s, 1)
    out["captured_m3"] = round(tot["inflow_m3"] - tot["spill_m3"], 1)
    out["equivalent_fillings"] = round(out["captured_m3"] / gross_m3, 2) if gross_m3 else None
    out["months"] = series
    out["closure_error_m3"] = round(tot["inflow_m3"] - tot["spill_m3"] - tot["evaporation_m3"]
                                    - tot["recharge_m3"] - s, 3)
    if perc_mm_day is None:
        out["recharge_m3"] = None
    if evap_mm_day is None:
        out["evaporation_m3"] = None
    return out
