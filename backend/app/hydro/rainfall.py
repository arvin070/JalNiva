"""M09 rainfall statistics from daily series (pure functions).

Seasons follow the India Meteorological Department convention:
winter Jan–Feb, pre-monsoon Mar–May, south-west monsoon Jun–Sep, north-east (post)
monsoon Oct–Dec. Kanniyakumari receives rain in both monsoons.

A year/season/month counts only if its daily record is at least `min_completeness`
complete; incomplete periods are reported, never silently filled.
"""

import math
import statistics as st
from collections import defaultdict
from datetime import date
from typing import Any

SEASONS = {"winter": (1, 2), "pre_monsoon": (3, 4, 5), "sw_monsoon": (6, 7, 8, 9),
           "ne_monsoon": (10, 11, 12)}
MONTH_SEASON = {m: s for s, months in SEASONS.items() for m in months}
RAINY_DAY_MM = 2.5  # IMD rainy-day threshold
EULER = 0.5772156649


def _days_in(year: int, months: tuple[int, ...]) -> int:
    import calendar
    return sum(calendar.monthrange(year, m)[1] for m in months)


def percentile(values: list[float], q: float) -> float | None:
    """Linear interpolation between order statistics (same as numpy 'linear')."""
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def summarise(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    out = {"n": len(values), "mean": round(st.fmean(values), 2),
           "median": round(st.median(values), 2), "min": round(min(values), 2),
           "max": round(max(values), 2)}
    if len(values) > 1:
        sd = st.stdev(values)
        out["std"] = round(sd, 2)
        out["cv"] = round(sd / out["mean"], 3) if out["mean"] else None
    for q in (20, 50, 80):
        out[f"p{q}"] = round(percentile(values, q), 2)
    return out


def gumbel(annual_max: list[float], periods=(2, 5, 10, 25, 50, 100)) -> dict[str, Any]:
    """Gumbel (EV1) by the method of moments with the frequency-factor standard error
    SE = s/√n · √(1 + 1.1396 K + 1.1 K²). Needs at least 10 years."""
    n = len(annual_max)
    if n < 10:
        return {"available": False,
                "reason": f"{n} complete years; at least 10 are needed for a frequency fit"}
    mean, s = st.fmean(annual_max), st.stdev(annual_max)
    alpha = math.sqrt(6) * s / math.pi
    u = mean - EULER * alpha
    out = []
    for t in periods:
        x = u - alpha * math.log(-math.log(1 - 1 / t))
        k = -(math.sqrt(6) / math.pi) * (EULER + math.log(math.log(t / (t - 1))))
        se = s / math.sqrt(n) * math.sqrt(1 + 1.1396 * k + 1.1 * k * k)
        out.append({"return_period_years": t, "depth_mm": round(x, 1),
                    "approx_95pct_interval_mm": [round(x - 1.96 * se, 1), round(x + 1.96 * se, 1)]})
    warn = "Return levels beyond about twice the record length are extrapolations." \
        if n < 50 else None
    return {"available": True, "method": "Gumbel EV1, method of moments", "years": n,
            "location_mm": round(u, 2), "scale_mm": round(alpha, 2), "return_levels": out,
            "caution": warn}


def analyse(series: list[tuple[date, float]], min_completeness: float = 0.9) -> dict[str, Any]:
    """Statistics for one station's daily series [(date, mm), ...]."""
    if not series:
        return {"available": False, "reason": "no observations"}
    by_day = {d: v for d, v in series}
    years = sorted({d.year for d in by_day})
    per_year, monthly, seasonal = [], defaultdict(list), defaultdict(list)
    annual_max: list[float] = []
    incomplete: list[dict] = []
    for y in years:
        days = {d: v for d, v in by_day.items() if d.year == y}
        expected = 366 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 365
        complete = len(days) / expected >= min_completeness
        rec: dict[str, Any] = {"year": y, "days": len(days),
                               "completeness": round(len(days) / expected, 4),
                               "complete": complete}
        if complete:
            vals = list(days.values())
            rec.update(total_mm=round(sum(vals), 1), max_1day_mm=round(max(vals), 1),
                       rainy_days=sum(1 for v in vals if v >= RAINY_DAY_MM))
            annual_max.append(max(vals))
        else:
            incomplete.append({"period": str(y), "completeness": rec["completeness"]})
        seasons = {}
        for name, months in SEASONS.items():
            sd = [v for d, v in days.items() if d.month in months]
            comp = len(sd) / _days_in(y, months)
            if comp >= min_completeness:
                seasons[name] = round(sum(sd), 1)
                seasonal[name].append(sum(sd))
            else:
                seasons[name] = None
        rec["seasons_mm"] = seasons
        for m in range(1, 13):
            md = [v for d, v in days.items() if d.month == m]
            if md and len(md) / _days_in(y, (m,)) >= min_completeness:
                monthly[m].append(sum(md))
        per_year.append(rec)
    complete_totals = [r["total_mm"] for r in per_year if r["complete"]]
    return {
        "available": True,
        "period": [min(by_day).isoformat(), max(by_day).isoformat()],
        "min_completeness": min_completeness,
        "years": per_year,
        "annual": summarise(complete_totals),
        "seasonal": {s: summarise(v) for s, v in seasonal.items()},
        "monthly_mean_mm": {m: round(st.fmean(v), 1) if v else None
                            for m, v in ((m, monthly.get(m, [])) for m in range(1, 13))},
        "annual_max_1day": summarise(annual_max),
        "extremes": gumbel(annual_max),
        "incomplete_periods": incomplete,
        "rainy_day_threshold_mm": RAINY_DAY_MM,
        "seasons_definition": {k: list(v) for k, v in SEASONS.items()},
    }


def scenarios(stats: dict[str, Any], percentiles: dict[str, float]) -> dict[str, Any]:
    """Dry / normal / heavy rainfall from the empirical distribution of complete years."""
    if not stats.get("available"):
        return {"available": False}
    complete = [r for r in stats["years"] if r["complete"]]
    out: dict[str, Any] = {"percentiles": percentiles, "basis": "complete years only",
                           "annual_mm": {}, "seasonal_mm": {}, "event_1day_mm": {}}
    totals = [r["total_mm"] for r in complete]
    maxes = [r["max_1day_mm"] for r in complete]
    for name, q in percentiles.items():
        out["annual_mm"][name] = round(percentile(totals, q), 1) if totals else None
        out["event_1day_mm"][name] = round(percentile(maxes, q), 1) if maxes else None
        for season in SEASONS:
            vals = [r["seasons_mm"][season] for r in stats["years"]
                    if r["seasons_mm"].get(season) is not None]
            out["seasonal_mm"].setdefault(season, {})[name] = \
                round(percentile(vals, q), 1) if vals else None
    out["years_used"] = len(complete)
    if len(complete) < 30:
        out["caution"] = (f"{len(complete)} complete years: percentiles are approximate; "
                          "30 years is the usual climatological standard.")
    return out


def representative_year(stats: dict[str, Any], season: str, q: float) -> int | None:
    """The complete-season year whose total is closest to the q-th percentile, so a
    scenario keeps a real day-by-day rainfall pattern."""
    years = [(r["year"], r["seasons_mm"][season]) for r in stats["years"]
             if r["seasons_mm"].get(season) is not None]
    if not years:
        return None
    target = percentile([v for _, v in years], q)
    return min(years, key=lambda yv: (abs(yv[1] - target), yv[0]))[0]
