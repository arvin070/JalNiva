"""M08 drainage job: stream network, topology, comparison, corridors, screening zones."""

import json
from typing import Any

import rasterio
from geoalchemy2.shape import from_shape, to_shape
from pyproj import Transformer
from rasterio.warp import transform_bounds
from shapely.geometry import Point, box
from shapely.ops import transform as shp_transform
from sqlalchemy import func, select

from app.core.exceptions import ValidationAppError
from app.models.geo import DrainageLine, DrainageNode, TerrainProduct, Watershed
from app.models.project import Project
from app.processing import drainage as dr
from app.processing import hydrology as hy
from app.processing.hydrology_job import FLOW_PRODUCTS, flow_inputs
from app.processing.jobs import JobContext, handler
from app.services.processing_io import input_version

SCREENING_NOTE = ("Screening only: segments meeting configurable terrain rules. Not a siting "
                  "decision — field verification, land status, hydrology and engineering "
                  "assessment by qualified staff are required.")


@handler("drainage")
def run(ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    with ctx.session() as db:
        fi = flow_inputs(db, ctx.project_id, p["flow_job_id"])
        project = db.get(Project, ctx.project_id)
        dem_v = input_version(db, project, fi["dem_version_id"])
        paths = {n: ctx.store.resolve(fi["rows"][n].raster_uri) for n in FLOW_PRODUCTS}
        dem_path = ctx.store.resolve(dem_v.storage_uri)
        is_demo = fi["is_demo"]
        epsg = fi["rows"]["flow_direction"].crs_epsg
        ref_rows = []
        if p.get("compare_reference", True):
            q = select(DrainageLine).where(DrainageLine.project_id == ctx.project_id,
                                           DrainageLine.origin == "import")
            if p.get("reference_dataset_version_id"):
                q = q.where(DrainageLine.dataset_version_id == p["reference_dataset_version_id"])
            ref_rows = [to_shape(r.geom) for r in db.scalars(q)]

    ctx.progress(0.05, "loading flow model")
    model = hy.load_flow(paths["flow_direction"], paths["flow_accumulation"], dem_path)
    down = hy.downstream_index(model)
    res, cell_area = abs(model.transform.a), model.cell_area_m2
    km2 = 1e6 / cell_area
    thr_km2 = p.get("threshold_km2", 0.5)
    thr = thr_km2 * km2
    if thr < 2:
        raise ValidationAppError(f"threshold_km2 {thr_km2} is below two DEM cells")

    ctx.progress(0.15, "extracting streams", f"threshold {thr_km2} km² = {thr:.0f} cells")
    segments, nodes = dr.extract(model, down, thr)
    if not segments:
        raise ValidationAppError("No streams at this threshold; lower threshold_km2")
    geo = dr.Geo(model)
    attrs = [dr.segment_attributes(s, geo, km2) for s in segments]

    # ---- uncertainty ------------------------------------------------------------------
    ctx.progress(0.35, "threshold sensitivity")
    base_len = dr.total_length_at(model, down, thr)
    half, double = dr.total_length_at(model, down, thr / 2), dr.total_length_at(model, down,
                                                                                  thr * 2)
    sensitivity = {"threshold_km2": thr_km2, "length_km": round(base_len / 1000, 3),
                   "length_km_at_half_threshold": round(half / 1000, 3),
                   "length_km_at_double_threshold": round(double / 1000, 3),
                   "relative_change_half": round(half / base_len - 1, 3) if base_len else None,
                   "relative_change_double": round(double / base_len - 1, 3) if base_len
                   else None}
    warnings = [
        f"Stream heads depend on the accumulation threshold ({thr_km2} km²): halving it "
        f"changes network length by {sensitivity['relative_change_half']:+.0%}, doubling it "
        f"by {sensitivity['relative_change_double']:+.0%}.",
        f"Streams are traced on a {res:g} m DEM with D8 routing; channels narrower than the "
        "cell size and man-made drains, canals and culverts are not represented.",
    ]
    flat_frac = dr.flat_stream_fraction(model, down, thr)
    if flat_frac > 0.3:
        warnings.append(f"{flat_frac:.0%} of stream cells fall less than 0.5% per step; "
                        "flow paths in flat areas (plains, paddy, coast) are unreliable.")
    if is_demo:
        warnings.append("DEMONSTRATION DATA: derived from a synthetic DEM.")
    for w in warnings:
        ctx.warn(w)

    # ---- comparison with imported rivers ---------------------------------------------------
    to_metric = Transformer.from_crs(4326, model.crs, always_xy=True)
    comparison: dict[str, Any] = {"available": False, "reason": "no imported streams"}
    lines_m = [a["line"] for a in attrs]
    if ref_rows:
        ctx.progress(0.45, "comparing with imported streams")
        ref_m = [shp_transform(lambda x, y, z=None: to_metric.transform(x, y), g)
                 for g in ref_rows]
        b = model.transform
        extent = box(b.c, b.f + model.shape[0] * b.e, b.c + model.shape[1] * b.a, b.f)
        comparison = dr.compare([ln for ln in lines_m if ln is not None], ref_m,
                                p.get("tolerance_m", 2 * res), extent)
        if comparison.get("available") and comparison["completeness"] < 0.5:
            ctx.warn(f"Only {comparison['completeness']:.0%} of imported streams lie within "
                     f"{comparison['tolerance_m']:g} m of derived streams; check the DEM, "
                     "threshold and the reference data's positional accuracy")
    match = iter(comparison.get("per_segment_match", []))

    # ---- corridors and screening zones -----------------------------------------------------
    ctx.progress(0.55, "corridors and intervention zones")
    width = p.get("corridor_width_per_order_m", 30.0)
    corr = dr.corridors([(a["line"], s.order) for s, a in zip(segments, attrs, strict=True)
                         if a["line"] is not None], width, p.get("corridor_min_order", 1))
    rules = {"orders": p.get("zone_orders", [1, 2, 3]),
             "slope_pct": p.get("zone_slope_pct", [0.5, 10.0]),
             "upstream_area_km2": p.get("zone_upstream_area_km2", [0.1, 25.0])}
    zones = []
    for s, a in zip(segments, attrs, strict=True):
        sl, area = a["channel_slope_pct"], a["upstream_area_km2"]
        if a["line"] is None or sl is None:
            continue
        if (s.order in rules["orders"] and rules["slope_pct"][0] <= sl <= rules["slope_pct"][1]
                and rules["upstream_area_km2"][0] <= area <= rules["upstream_area_km2"][1]):
            zones.append(dr.as_feature(
                geo.to_wgs84(a["line"].buffer(width * s.order / 2, cap_style="flat")),
                {"segment_key": s.key, "strahler_order": s.order, "channel_slope_pct": sl,
                 "upstream_area_km2": area, "length_m": a["length_m"],
                 "reasons": [f"Strahler order {s.order} in {rules['orders']}",
                             f"channel slope {sl}% in {rules['slope_pct']}",
                             f"upstream area {area} km² in {rules['upstream_area_km2']}"],
                 "status": "screening_candidate", "note": SCREENING_NOTE}))

    # ---- persist -------------------------------------------------------------------------
    ctx.progress(0.7, "storing network topology")
    with ctx.session() as db:
        node_rows: dict[int, DrainageNode] = {}
        for key, n in nodes.items():
            lon, lat = geo.to4326.transform(*geo.xy(key))
            z = model.dem.flat[key]
            node_rows[key] = DrainageNode(
                project_id=ctx.project_id, job_id=ctx.job_id, node_type=n.node_type,
                stream_order=n.order, upstream_area_km2=round(float(model.acc.flat[key]) / km2, 4),
                elevation_m=float(z) if z == z else None, is_demo=is_demo,
                geom=from_shape(Point(lon, lat), srid=4326))
            db.add(node_rows[key])
        db.flush()
        seg_rows: dict[int, DrainageLine] = {}
        for s, a in zip(segments, attrs, strict=True):
            if a["line"] is None:
                continue
            frac = next(match, None) if comparison.get("available") else None
            seg_rows[s.key] = DrainageLine(
                project_id=ctx.project_id, job_id=ctx.job_id, origin="model", is_demo=is_demo,
                created_by_id=ctx.user_id, dataset_version_id=fi["dem_version_id"],
                segment_key=s.key, stream_order=s.order, shreve_magnitude=s.shreve,
                length_m=a["length_m"], upstream_area_km2=a["upstream_area_km2"],
                channel_slope_pct=a["channel_slope_pct"], reference_match_fraction=frac,
                from_node_id=node_rows[s.from_node].id, to_node_id=node_rows[s.to_node].id,
                confidence=None, geom=from_shape(geo.to_wgs84(a["line"]), srid=4326),
                notes=f"Derived at threshold {thr_km2} km² (D8)")
            db.add(seg_rows[s.key])
        db.flush()
        for s in segments:
            if s.key in seg_rows and s.downstream in seg_rows:
                seg_rows[s.key].downstream_line_id = seg_rows[s.downstream].id
        db.flush()

        # Drainage density per watershed (PostGIS, geodesic lengths) for a delineation job.
        densities = []
        if p.get("watershed_job_id"):
            for w in db.scalars(select(Watershed).where(
                    Watershed.project_id == ctx.project_id,
                    Watershed.job_id == p["watershed_job_id"])):
                length = db.scalar(select(func.coalesce(func.sum(func.ST_Length(
                    func.Geography(func.ST_Intersection(DrainageLine.geom, w.geom)))), 0))
                    .where(DrainageLine.job_id == ctx.job_id,
                           func.ST_Intersects(DrainageLine.geom, w.geom)))
                dd = (length / 1000) / (w.area_m2 / 1e6) if w.area_m2 else None
                densities.append({"watershed_id": str(w.id), "code": w.code,
                                  "stream_length_km": round(length / 1000, 3),
                                  "area_km2": round(w.area_m2 / 1e6, 4),
                                  "drainage_density_km_per_km2": round(dd, 4) if dd else None})
                w.drainage_meta = {**(w.drainage_meta or {}), "drainage_density": {
                    "job_id": str(ctx.job_id), "threshold_km2": thr_km2,
                    "km_per_km2": round(dd, 4) if dd else None}}
        area_km2 = model.valid.sum() * cell_area / 1e6
        overall = {"stream_length_km": round(sum(a["length_m"] for a in attrs) / 1000, 3),
                   "area_km2": round(area_km2, 4),
                   "drainage_density_km_per_km2": round(
                       sum(a["length_m"] for a in attrs) / 1000 / area_km2, 4)}

        # Map layers as GeoJSON files (network export, corridors, screening zones).
        network_fc = {"type": "FeatureCollection", "features": [
            dr.as_feature(geo.to_wgs84(a["line"]),
                          {"segment_key": s.key, "strahler_order": s.order,
                           "shreve_magnitude": s.shreve, "length_m": a["length_m"],
                           "upstream_area_km2": a["upstream_area_km2"],
                           "channel_slope_pct": a["channel_slope_pct"],
                           "downstream_segment_key": s.downstream})
            for s, a in zip(segments, attrs, strict=True) if a["line"] is not None]}
        layers = {"stream_network": network_fc,
                  "drainage_corridors": {"type": "FeatureCollection", "features": (
                      [dr.as_feature(geo.to_wgs84(corr), {"width_per_order_m": width})]
                      if corr is not None else [])},
                  "intervention_zones": {"type": "FeatureCollection", "features": zones,
                                         "properties": {"rules": rules,
                                                        "note": SCREENING_NOTE}}}
        with rasterio.open(dem_path) as src:
            footprint = box(*transform_bounds(src.crs, "EPSG:4326", *src.bounds,
                                              densify_pts=21))
        layer_ids = {}
        for name, fc in layers.items():
            path = ctx.work_dir / f"{name}.geojson"
            path.write_text(json.dumps(fc))
            obj = ctx.store.put_file(path, path.name, 2 * 1024**3, area="processed")
            tp = TerrainProduct(project_id=ctx.project_id, product_type=name,
                                raster_uri=ctx.store.uri(obj), checksum_sha256=obj.sha256,
                                file_format="geojson", crs_epsg=epsg, resolution_m=res,
                                units="vector", stats={"features": len(fc["features"])},
                                footprint=from_shape(footprint, srid=4326), job_id=ctx.job_id,
                                dataset_version_id=fi["dem_version_id"], origin="model",
                                is_demo=is_demo, created_by_id=ctx.user_id,
                                parameters={"threshold_km2": thr_km2},
                                limitations=warnings, notes=name.replace("_", " "))
            db.add(tp)
            db.flush()
            layer_ids[name] = str(tp.id)
        db.commit()

    orders: dict[int, int] = {}
    for s in segments:
        orders[s.order] = orders.get(s.order, 0) + 1
    return {"threshold_km2": thr_km2, "threshold_cells": round(thr, 1),
            "segments": len(seg_rows), "nodes": {t: sum(1 for n in nodes.values()
                                                       if n.node_type == t)
                                                for t in ("source", "confluence", "outlet")},
            "max_order": max(orders), "segments_per_order": orders,
            "density": {"overall": overall, "per_watershed": densities},
            "comparison": {k: v for k, v in comparison.items() if k != "per_segment_match"},
            "sensitivity": sensitivity, "intervention_zones": len(zones),
            "screening_rules": rules, "layers": layer_ids, "uncertainty_warnings": warnings}
