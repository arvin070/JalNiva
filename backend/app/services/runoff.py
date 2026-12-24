"""M09 runoff estimation service: inputs → per-unit SCS-CN → watershed and aggregate totals.

Double counting: delineated watersheds (M07) are split into incremental units (each cell
belongs to exactly one unit). A selection is expanded to the set of units it covers, and
every unit is counted once in the aggregate, however many selected watersheds contain it.
Hand-drawn watersheds have no topology, so overlapping ones are refused.
"""

import uuid
from collections import defaultdict
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from geoalchemy2.shape import to_shape
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.mask import mask as rio_mask
from shapely.geometry import mapping
from shapely.ops import transform as shp_transform
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.core.exceptions import NotFoundError, ValidationAppError
from app.geo.crs import project as to_metric
from app.hydro import scs
from app.ingest.storage import ObjectStore
from app.models.geo import Watershed, WatershedLink
from app.models.hydro import RainfallObservation
from app.models.project import Project
from app.services.processing_io import gdal_path, input_version

DISCLAIMER = ("SCS-CN estimates gross surface runoff. It is not groundwater recharge and not "
              "a storable yield: evaporation, abstractions, channel losses and baseflow are "
              "not included. Values are planning estimates with the stated uncertainty.")


# ---- rainfall ----------------------------------------------------------------------------


def station_series(db: Session, project: Project, station_id: str | None,
                   dataset_version_id: uuid.UUID | None) -> tuple[str, list]:
    q = select(RainfallObservation.station_id, func.count()).where(
        RainfallObservation.project_id == project.id)
    if dataset_version_id:
        q = q.where(RainfallObservation.dataset_version_id == dataset_version_id)
    stations = dict(db.execute(q.group_by(RainfallObservation.station_id)).all())
    if not stations:
        raise ValidationAppError("No rainfall observations imported for this project")
    if station_id is None:
        if len(stations) > 1:
            raise ValidationAppError("Several stations available; choose station_id",
                                     details={"stations": sorted(stations)})
        station_id = next(iter(stations))
    if station_id not in stations:
        raise NotFoundError(f"Station '{station_id}' not found")
    q = select(RainfallObservation.obs_date, RainfallObservation.rainfall_mm).where(
        RainfallObservation.project_id == project.id,
        RainfallObservation.station_id == station_id)
    if dataset_version_id:
        q = q.where(RainfallObservation.dataset_version_id == dataset_version_id)
    return station_id, [(d, v) for d, v in db.execute(q.order_by(RainfallObservation.obs_date))]


# ---- watershed units ---------------------------------------------------------------------


def resolve_units(db: Session, project: Project, ids: list[uuid.UUID]) -> dict[str, Any]:
    selected = []
    for wid in ids:
        w = db.get(Watershed, wid)
        if w is None or w.project_id != project.id:
            raise NotFoundError(f"Watershed {wid} not found")
        selected.append(w)
    children: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for up, down in db.execute(select(WatershedLink.upstream_id, WatershedLink.downstream_id)
                               .where(WatershedLink.project_id == project.id)):
        children[down].append(up)

    units: dict[uuid.UUID, Watershed] = {}
    covers: dict[uuid.UUID, list[uuid.UUID]] = {}
    manual = [w for w in selected if w.incremental_geom is None]
    for w in selected:
        if w.incremental_geom is None:
            units[w.id] = w
            covers[w.id] = [w.id]
            continue
        stack, seen = [w.id], []
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.append(x)
            stack.extend(children.get(x, []))
        for x in seen:
            units.setdefault(x, db.get(Watershed, x))
        covers[w.id] = seen
    # Manual polygons: refuse overlaps with any other selected area.
    wa, wb = aliased(Watershed), aliased(Watershed)
    for a in manual:
        for b in selected:
            if b.id == a.id:
                continue
            inter = db.scalar(select(func.ST_Area(func.Geography(func.ST_Intersection(
                wa.geom, wb.geom)))).where(wa.id == a.id, wb.id == b.id))
            if inter and inter > 0.01 * min(a.area_m2 or 1, b.area_m2 or 1):
                raise ValidationAppError(
                    f"Watersheds '{a.name}' and '{b.name}' overlap but have no flow topology; "
                    "select non-overlapping watersheds to avoid double counting")
    nested = []
    for w in selected:
        for other in selected:
            if other.id != w.id and other.id in covers[w.id]:
                nested.append({"upstream": str(other.id), "contained_in": str(w.id)})
    return {"selected": selected, "units": units, "covers": covers, "nested": nested}


def unit_area_m2(w: Watershed) -> float:
    return float(w.incremental_area_m2 if w.incremental_geom is not None else w.area_m2)


def unit_geom(w: Watershed):
    return to_shape(w.incremental_geom if w.incremental_geom is not None else w.geom)


# ---- land use / soil composition -------------------------------------------------------


def composition_from_layers(db: Session, store: ObjectStore, project: Project, geom_4326,
                            spec: dict[str, Any]) -> tuple[list[dict], dict[str, Any]]:
    """Area fractions of (land use, HSG) inside a polygon from LULC and soil layers."""
    class_map = {str(k): v for k, v in (spec.get("class_map") or {}).items()}
    if not class_map:
        raise ValidationAppError("class_map (LULC class → land-use key) is required")
    epsg = project.metric_crs_epsg
    geom_m = to_metric(geom_4326, epsg)
    lv = input_version(db, project, spec["landuse_version_id"], kinds=("lulc",))
    soil = None
    if spec.get("soil_version_id"):
        sv = input_version(db, project, spec["soil_version_id"], kinds=("soil",))
        soil = gpd.read_file(gdal_path(store, sv), engine="pyogrio").to_crs(epsg)
        field = spec.get("hsg_field") or "hsg"
        if field not in soil.columns:
            raise ValidationAppError(f"Soil layer has no field '{field}'")
        soil = soil[[field, "geometry"]].rename(columns={field: "hsg"})
        soil = gpd.clip(soil, geom_m)
    default_hsg = spec.get("default_hsg")
    if soil is None and not default_hsg:
        raise ValidationAppError("Give soil_version_id + hsg_field, or default_hsg")

    areas: dict[tuple[str, str], float] = defaultdict(float)
    unmapped: dict[str, float] = defaultdict(float)
    if lv.file_format == "geotiff":
        with rasterio.open(store.resolve(lv.storage_uri)) as src:
            g = shp_transform(_tf(epsg, src.crs), geom_m) if src.crs.to_epsg() != epsg \
                else geom_m
            data, tr = rio_mask(src, [mapping(g)], crop=True, filled=True,
                                nodata=src.nodata if src.nodata is not None else 0)
            band, cell = data[0], abs(tr.a * tr.e)
            inside = rasterize([mapping(g)], out_shape=band.shape, transform=tr, fill=0,
                               default_value=1).astype(bool)
            if src.nodata is not None:
                inside &= band != src.nodata
            if soil is not None:
                codes = {h: i + 1 for i, h in enumerate(scs.HSG)}
                shapes = [(mapping(shp_transform(_tf(epsg, src.crs), geom)), codes.get(
                    str(h).strip().upper(), 0)) for geom, h in zip(soil.geometry, soil["hsg"],
                                                                   strict=True)]
                hsg_grid = rasterize(shapes, out_shape=band.shape, transform=tr, fill=0) \
                    if shapes else np.zeros(band.shape, "uint8")
            for val in np.unique(band[inside]):
                sel = inside & (band == val)
                key = class_map.get(str(int(val)) if float(val).is_integer() else str(val))
                if key is None:
                    unmapped[str(val)] += float(sel.sum()) * cell
                    continue
                if soil is None:
                    areas[(key, default_hsg)] += float(sel.sum()) * cell
                else:
                    for i, h in enumerate(scs.HSG, start=1):
                        areas[(key, h)] += float((sel & (hsg_grid == i)).sum()) * cell
                    if default_hsg:
                        areas[(key, default_hsg)] += float((sel & (hsg_grid == 0)).sum()) * cell
    else:
        lu = gpd.read_file(gdal_path(store, lv), engine="pyogrio").to_crs(epsg)
        field = spec.get("landuse_field") or "class"
        if field not in lu.columns:
            raise ValidationAppError(f"LULC layer has no field '{field}'")
        lu = gpd.clip(lu[[field, "geometry"]], geom_m)
        parts = gpd.overlay(lu, soil, how="intersection") if soil is not None else lu
        for _, row in parts.iterrows():
            key = class_map.get(str(row[field]))
            if key is None:
                unmapped[str(row[field])] += row.geometry.area
                continue
            h = str(row["hsg"]).strip().upper() if soil is not None else default_hsg
            areas[(key, h)] += row.geometry.area
    if unmapped:
        raise ValidationAppError("LULC classes without a land-use mapping",
                                 details={"unmapped_area_m2": {k: round(v, 1)
                                                               for k, v in unmapped.items()}})
    areas = {k: v for k, v in areas.items() if v > 0 and k[1] in scs.HSG}
    total = sum(areas.values())
    if total <= 0:
        raise ValidationAppError("No classified land use / soil area inside the watershed")
    coverage = total / geom_m.area
    comp = [{"land_use": k[0], "hsg": k[1], "fraction": v / total} for k, v in areas.items()]
    return comp, {"classified_area_m2": round(total, 1), "coverage": round(coverage, 4),
                  "landuse_version_id": str(lv.id),
                  "method": "raster zonal counts" if lv.file_format == "geotiff"
                  else "vector overlay"}


def _tf(epsg: int, crs):
    t = Transformer.from_crs(epsg, crs, always_xy=True)
    return lambda x, y, z=None: t.transform(x, y)


# ---- estimation --------------------------------------------------------------------------


def _range_event(p_mm: float, comps, lam: float, amc: str) -> dict[str, Any]:
    vals = [scs.event(p_mm, comps, lam=lm, amc=a)["runoff_mm"]
            for lm in (0.2, 0.05) for a in ("I", "II", "III")]
    return {"low_mm": round(min(vals), 2), "high_mm": round(max(vals), 2),
            "basis": "AMC I–III × λ ∈ {0.05, 0.2}"}


def _shift_cn(comps, delta: float):
    return [scs.Component(c.land_use, c.hsg, c.fraction,
                          float(min(100, max(30, c.cn + delta))), c.cn_source) for c in comps]


def sensitivity_event(p_mm: float, comps, lam: float, amc: str) -> list[dict[str, Any]]:
    base = scs.event(p_mm, comps, lam=lam, amc=amc)["runoff_mm"]
    cases = [
        ("Curve number ±5", scs.event(p_mm, _shift_cn(comps, -5), lam=lam, amc=amc),
         scs.event(p_mm, _shift_cn(comps, 5), lam=lam, amc=amc)),
        ("Rainfall ±20%", scs.event(p_mm * 0.8, comps, lam=lam, amc=amc),
         scs.event(p_mm * 1.2, comps, lam=lam, amc=amc)),
        ("Initial abstraction λ 0.05 / 0.2", scs.event(p_mm, comps, lam=0.05, amc=amc),
         scs.event(p_mm, comps, lam=0.2, amc=amc)),
        ("Antecedent moisture I / III", scs.event(p_mm, comps, lam=lam, amc="I"),
         scs.event(p_mm, comps, lam=lam, amc="III")),
    ]
    out = []
    for name, lo, hi in cases:
        a, b = lo["runoff_mm"], hi["runoff_mm"]
        out.append({"parameter": name, "low_mm": round(min(a, b), 2),
                    "high_mm": round(max(a, b), 2), "base_mm": round(base, 2),
                    "swing_mm": round(abs(b - a), 2)})
    return sorted(out, key=lambda r: -r["swing_mm"])


def volumes(depth_mm: float, area_m2: float) -> float:
    return round(depth_mm / 1000 * area_m2, 1)
