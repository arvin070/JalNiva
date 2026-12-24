"""Vector and tabular preprocessing: CRS, AOI clip, repair, duplicates, units, gaps."""

import csv
import hashlib
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import pandas as pd
import shapely
from shapely.geometry import LineString, MultiLineString, MultiPoint, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry

from app.core.exceptions import ValidationAppError
from app.processing.raster_ops import unit_factor

_FAMILY = {"Polygon": (Polygon, MultiPolygon), "MultiPolygon": (Polygon, MultiPolygon),
           "LineString": (LineString, MultiLineString),
           "MultiLineString": (LineString, MultiLineString),
           "Point": (Point, MultiPoint), "MultiPoint": (Point, MultiPoint)}


def _keep_family(geom: BaseGeometry, family: tuple) -> BaseGeometry | None:
    """After make_valid, keep only parts of the original dimension (a repaired polygon may
    yield stray lines/points)."""
    if isinstance(geom, family):
        return geom
    parts = [g for g in getattr(geom, "geoms", []) if isinstance(g, family)]
    if not parts:
        return None
    if family[0] is Polygon:
        polys = [p for g in parts for p in getattr(g, "geoms", [g])]
        return MultiPolygon(polys)
    if family[0] is LineString:
        lines = [p for g in parts for p in getattr(g, "geoms", [g])]
        return MultiLineString(lines)
    return MultiPoint([p for g in parts for p in getattr(g, "geoms", [g])])


def process_vector(gdf: gpd.GeoDataFrame, *, aoi_4326: BaseGeometry | None, repair: bool,
                   dedupe: bool, explode: bool) -> tuple[gpd.GeoDataFrame, dict[str, Any]]:
    report: dict[str, Any] = {"input_features": len(gdf)}
    if gdf.crs is None:
        raise ValidationAppError("Vector data has no CRS")
    report["source_crs"] = gdf.crs.to_string()
    gdf = gdf.to_crs(4326)
    gdf["geometry"] = shapely.force_2d(gdf.geometry.values)

    empty = gdf.geometry.is_empty | gdf.geometry.isna()
    report["empty_removed"] = int(empty.sum())
    gdf = gdf[~empty].copy()

    invalid = ~gdf.geometry.is_valid
    report["invalid"] = int(invalid.sum())
    if report["invalid"]:
        if not repair:
            raise ValidationAppError(f"{report['invalid']} invalid geometries; enable repair")
        fixed = []
        for geom in gdf.geometry:
            if geom.is_valid:
                fixed.append(geom)
                continue
            fam = _FAMILY.get(geom.geom_type)
            g = shapely.make_valid(geom)
            fixed.append(_keep_family(g, fam) if fam else g)
        gdf["geometry"] = fixed
        dropped = gdf.geometry.isna()
        report["repaired"] = report["invalid"] - int(dropped.sum())
        report["unrepairable_removed"] = int(dropped.sum())
        gdf = gdf[~dropped].copy()

    if aoi_4326 is not None:
        before = len(gdf)
        gdf = gpd.clip(gdf, aoi_4326)
        gdf = gdf[~gdf.geometry.is_empty]
        report["outside_aoi_removed"] = before - len(gdf)

    if explode:
        before = len(gdf)
        gdf = gdf.explode(index_parts=False).reset_index(drop=True)
        report["exploded_parts_added"] = len(gdf) - before

    if dedupe:
        # Duplicates: identical normalised geometry AND identical attributes.
        cols = [c for c in gdf.columns if c != "geometry"]
        keys = [
            hashlib.sha256(shapely.normalize(g).wkb + repr(tuple(r)).encode()).hexdigest()
            for g, r in zip(gdf.geometry, gdf[cols].itertuples(index=False), strict=True)
        ]
        dup = pd.Series(keys, index=gdf.index).duplicated()
        report["duplicates_removed"] = int(dup.sum())
        gdf = gdf[~dup.values].copy()

    report["output_features"] = len(gdf)
    nulls = {c: int(gdf[c].isna().sum()) for c in gdf.columns
             if c != "geometry" and int(gdf[c].isna().sum())}
    report["null_attributes"] = nulls
    return gdf, report


# ---- tables (rainfall / groundwater CSV) --------------------------------------------


def _as_date(v: str) -> date | None:
    try:
        return pd.to_datetime(v, dayfirst=False, errors="raise").date()
    except (ValueError, TypeError):
        return None


def process_table(src: Path, dst: Path, *, mapping: dict[str, str | None], kind: str,
                  aoi_4326: BaseGeometry | None, from_unit: str | None, to_unit: str,
                  dedupe: bool, station_col: str | None) -> dict[str, Any]:
    """Normalise an observation CSV to columns: station,date,lon,lat,value."""
    report: dict[str, Any] = {"kind": kind, "unit": to_unit}
    factor = unit_factor(from_unit, to_unit)
    report["unit_factor"] = factor
    rows: list[tuple] = []
    bad = defaultdict(int)
    with open(src, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            d = _as_date(r.get(mapping["date"] or "", ""))
            try:
                v = float(r[mapping["value"]]) * factor
            except (TypeError, ValueError, KeyError):
                bad["non_numeric_value"] += 1
                continue
            if d is None:
                bad["bad_date"] += 1
                continue
            if kind == "rainfall" and v < 0:
                bad["negative_rainfall"] += 1
                continue
            lon = lat = None
            if mapping.get("lon") and mapping.get("lat"):
                try:
                    lon, lat = float(r[mapping["lon"]]), float(r[mapping["lat"]])
                except (TypeError, ValueError):
                    bad["bad_coordinates"] += 1
                    continue
                if aoi_4326 is not None and not aoi_4326.intersects(Point(lon, lat)):
                    bad["outside_aoi"] += 1
                    continue
            station = (r.get(station_col) if station_col else None) or (
                f"{lon:.5f},{lat:.5f}" if lon is not None else "series")
            rows.append((station, d, lon, lat, round(v, 4)))
    report["input_rows_rejected"] = dict(bad)

    if dedupe:
        seen: dict[tuple, tuple] = {}
        conflicts = 0
        for row in rows:
            key = (row[0], row[1])
            if key in seen and seen[key][4] != row[4]:
                conflicts += 1
            seen.setdefault(key, row)
        report["duplicates_removed"] = len(rows) - len(seen)
        report["conflicting_duplicates"] = conflicts  # same station+date, different value
        rows = list(seen.values())
    rows.sort(key=lambda r: (r[0], r[1]))

    gaps: dict[str, Any] = {}
    by_station: dict[str, list[date]] = defaultdict(list)
    for r in rows:
        by_station[r[0]].append(r[1])
    for st, dates in by_station.items():
        dates = sorted(set(dates))
        span = (dates[-1] - dates[0]).days + 1
        if kind == "rainfall":  # daily series expected
            missing = span - len(dates)
            runs = []
            for a, b in zip(dates, dates[1:], strict=False):
                if (b - a).days > 1:
                    runs.append([(a + timedelta(days=1)).isoformat(),
                                 (b - timedelta(days=1)).isoformat()])
            gaps[st] = {"first": dates[0].isoformat(), "last": dates[-1].isoformat(),
                        "days_expected": span, "days_present": len(dates),
                        "missing_days": missing,
                        "completeness_pct": round(100 * len(dates) / span, 2),
                        "gap_ranges": runs[:100]}
        else:
            gaps[st] = {"first": dates[0].isoformat(), "last": dates[-1].isoformat(),
                        "observations": len(dates)}
    report["series"] = gaps
    report["output_rows"] = len(rows)
    if not rows:
        raise ValidationAppError("No valid rows remain after preprocessing", details=report)

    with open(dst, "w", newline="") as fh:
        w = csv.writer(fh)
        value_col = {"rainfall": "rainfall_mm", "groundwater": "depth_mbgl"}.get(kind, "value")
        w.writerow(["station", "date", "lon", "lat", value_col])
        for st, d, lon, lat, v in rows:
            w.writerow([st, d.isoformat(), lon if lon is not None else "",
                        lat if lat is not None else "", v])
    return report
