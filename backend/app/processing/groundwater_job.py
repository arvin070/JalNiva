"""M10 job: soil, infiltration, groundwater layers on the DEM grid."""

import json
from collections import defaultdict
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from geoalchemy2.shape import from_shape, to_shape
from pyproj import Transformer
from rasterio.features import geometry_mask, rasterize, shapes
from rasterio.warp import transform_bounds, transform_geom
from scipy import ndimage
from shapely.geometry import box, mapping, shape
from shapely.ops import unary_union
from sqlalchemy import select

from app.core.exceptions import ValidationAppError
from app.hydro import groundwater as gw
from app.models.geo import DrainageLine, TerrainProduct
from app.models.hydro import AnalysisResult
from app.models.project import Project
from app.models.subsurface import GroundwaterObservation, InfiltrationObservation
from app.processing import terrain
from app.processing.jobs import JobContext, handler, params_hash, software_versions
from app.services.aoi import resolve_aoi
from app.services.processing_io import gdal_path, input_version, version_ref

DISCLAIMER = (
    "These layers rank relative potential and vulnerability for planning. The recharge "
    "potential index is not a recharge volume, and runoff available at the surface (M09) "
    "is not groundwater recharge. Actual recharge needs a water balance and field evidence "
    "(e.g. water-table fluctuation, infiltration tests).")

GEOLOGY_SCORES = {"high": 1.0, "moderate": 0.6, "low": 0.3, "very_low": 0.1}
DEFAULT_WEIGHTS = {
    "infiltration": {"soil": 0.5, "slope": 0.3, "infiltration_tests": 0.2},
    "recharge": {"soil": 0.25, "slope": 0.2, "geology": 0.25, "drainage_density": 0.15,
                 "depth_to_water": 0.15},
}


def _cell_centres(transform, shape_):
    rows, cols = np.indices(shape_)
    xs, ys = rasterio.transform.xy(transform, rows.ravel(), cols.ravel())
    return np.asarray(xs), np.asarray(ys)


@handler("soil_groundwater")
def run(ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    with ctx.session() as db:
        project = db.get(Project, ctx.project_id)
        dem_v = input_version(db, project, p["dem_version_id"], kinds=("dem",),
                              formats=("geotiff",))
        dem_path, dem_ref, is_demo = ctx.store.resolve(dem_v.storage_uri), version_ref(dem_v), \
            dem_v.dataset.is_demo
        aoi, aoi_meta = resolve_aoi(db, project, p.get("aoi") or {"type": "none"})
        layers_in: dict[str, Any] = {}
        for key, kinds in (("soil", ("soil",)), ("geology", ("geology",))):
            spec = p.get(key)
            if spec:
                v = input_version(db, project, spec["version_id"], kinds=kinds)
                layers_in[key] = (gdal_path(ctx.store, v), version_ref(v),
                                  v.dataset.is_demo)
        q = select(GroundwaterObservation).where(
            GroundwaterObservation.project_id == ctx.project_id)
        gwp = p.get("groundwater") or {}
        if gwp.get("dataset_version_id"):
            q = q.where(GroundwaterObservation.dataset_version_id == gwp["dataset_version_id"])
        wells = defaultdict(list)
        coords = {}
        for o in db.scalars(q):
            wells[o.well_id].append((o.obs_date, o.depth_mbgl))
            pt = to_shape(o.geom)
            coords[o.well_id] = (pt.x, pt.y)
        tests = [(to_shape(t.geom), t.rate_mm_h) for t in db.scalars(select(
            InfiltrationObservation).where(InfiltrationObservation.project_id == ctx.project_id))]
        streams = []
        if p.get("drainage_job_id"):
            streams = [to_shape(s.geom) for s in db.scalars(select(DrainageLine).where(
                DrainageLine.project_id == ctx.project_id,
                DrainageLine.job_id == p["drainage_job_id"]))]
            if not streams:
                raise ValidationAppError("drainage_job_id has no stream segments")

    ctx.progress(0.05, "reading DEM grid")
    with rasterio.open(dem_path) as src:
        if src.crs is None or not src.crs.is_projected:
            raise ValidationAppError("DEM must be in a projected CRS")
        if src.width * src.height > ctx.settings.max_hydrology_cells:
            raise ValidationAppError("DEM grid too large for in-memory overlay")
        z = src.read(1).astype("float64")
        tr, crs, nod = src.transform, src.crs, src.nodata
        profile = src.profile
        footprint = box(*transform_bounds(crs, "EPSG:4326", *src.bounds, densify_pts=21))
    valid = np.isfinite(z) if nod is None else (z != nod) & np.isfinite(z)
    if aoi is not None:
        valid &= ~geometry_mask([transform_geom("EPSG:4326", crs, mapping(aoi))],
                                out_shape=z.shape, transform=tr)
    z[~valid] = np.nan
    res = abs(tr.a)
    cell_area = abs(tr.a * tr.e)
    shp = z.shape
    padded = np.pad(z, 1, constant_values=np.nan)
    slope_pct = terrain.slope_aspect(padded, res, res)[1]
    to_grid = Transformer.from_crs(4326, crs, always_xy=True)
    report: dict[str, Any] = {"aoi": aoi_meta, "grid": {"crs": crs.to_string(),
                                                        "resolution_m": res,
                                                        "cells": int(valid.sum())}}
    inputs = [dem_ref]
    demo = is_demo

    # ---- soil ---------------------------------------------------------------------------
    ctx.progress(0.15, "rasterising soil and geology")
    hsg_grid = soil_perm = soil_media = None
    if "soil" in layers_in:
        path, ref, d = layers_in["soil"]
        inputs.append(ref)
        demo |= d
        spec = p["soil"]
        soil = gpd.read_file(path, engine="pyogrio").to_crs(crs)
        missing_fields = [f for f in (spec.get("hsg_field"), spec.get("texture_field"),
                                      spec.get("permeability_field")) if f and f not in soil]
        if missing_fields:
            raise ValidationAppError(f"Soil layer lacks fields {missing_fields}",
                                     details={"fields": [c for c in soil.columns
                                                         if c != "geometry"]})
        if spec.get("hsg_field"):
            codes = {h: i + 1 for i, h in enumerate(gw.HSG_SCORE)}
            hsg_grid = rasterize(
                [(mapping(g), codes.get(str(h).strip().upper(), 0))
                 for g, h in zip(soil.geometry, soil[spec["hsg_field"]], strict=True)],
                out_shape=shp, transform=tr, fill=0, dtype="uint8")
        if spec.get("permeability_field"):
            perm = [(mapping(g), float(v)) for g, v in zip(
                soil.geometry, soil[spec["permeability_field"]], strict=True)
                if v is not None and v == v]
            soil_perm = rasterize(perm, out_shape=shp, transform=tr, fill=np.nan,
                                  dtype="float64") if perm else None
        if spec.get("texture_field"):
            ratings = [(mapping(g), gw.soil_media_rating(str(t)))
                       for g, t in zip(soil.geometry, soil[spec["texture_field"]], strict=True)]
            unrated = sorted({str(t) for (_, r), t in zip(ratings, soil[spec["texture_field"]],
                                                          strict=True) if r is None})
            if unrated:
                ctx.warn(f"Soil textures without a DRASTIC rating (left out of S): {unrated}")
            rated = [(g, float(r)) for g, r in ratings if r is not None]
            soil_media = rasterize(rated, out_shape=shp, transform=tr, fill=np.nan,
                                   dtype="float64") if rated else None
    soil_score = None
    if soil_perm is not None and np.isfinite(soil_perm).any():
        soil_score = gw.permeability_score(soil_perm)
        report["soil_factor"] = "measured permeability (log-scaled 1–100 mm/h)"
    elif hsg_grid is not None:
        lut = np.array([np.nan] + list(gw.HSG_SCORE.values()))
        soil_score = lut[hsg_grid]
        report["soil_factor"] = "hydrologic soil group (A=1, B=0.75, C=0.4, D=0.1)"

    geology_score = None
    if "geology" in layers_in:
        path, ref, d = layers_in["geology"]
        inputs.append(ref)
        demo |= d
        spec = p["geology"]
        if not spec.get("source"):
            raise ValidationAppError("geology.source (basis of the permeability classes) is "
                                     "required")
        geo = gpd.read_file(path, engine="pyogrio").to_crs(crs)
        cmap = {str(k): v for k, v in spec.get("class_map", {}).items()}
        unknown = sorted({str(v) for v in geo[spec["field"]]} - set(cmap))
        if unknown:
            raise ValidationAppError("Geology classes without a permeability class",
                                     details={"unmapped": unknown})
        geology_score = rasterize(
            [(mapping(g), GEOLOGY_SCORES[cmap[str(v)]]) for g, v in
             zip(geo.geometry, geo[spec["field"]], strict=True)],
            out_shape=shp, transform=tr, fill=np.nan, dtype="float64")
        report["geology"] = {"source": spec["source"], "class_scores": GEOLOGY_SCORES}

    # ---- groundwater depth ----------------------------------------------------------------
    ctx.progress(0.3, "groundwater observations")
    pre = tuple(gwp.get("pre_months", [4, 5]))
    post = tuple(gwp.get("post_months", [11, 12]))
    season = gwp.get("season", "pre_monsoon")
    gx, gy = _cell_centres(tr, shp)
    gmask = valid.ravel()
    aoi_area = float(valid.sum()) * cell_area
    well_summ, px, py, pv = {}, [], [], []
    for wid, recs in wells.items():
        s = gw.well_seasons(recs, pre, post)
        well_summ[wid] = {"records": s["records"], "trend": s["trend"],
                          "years_missing_a_season": s["years_missing_a_season"]}
        key = "pre_monsoon_m" if season == "pre_monsoon" else "post_monsoon_m"
        vals = [y[key] for y in s["years"] if y[key] is not None]
        if not vals:
            continue
        x, y = to_grid.transform(*coords[wid])
        px.append(x)
        py.append(y)
        pv.append(float(np.mean(vals)))
    px, py, pv = np.array(px), np.array(py), np.array(pv)
    depth = depth_spread = depth_dist = None
    max_d = gwp.get("max_distance_m", 5000.0)
    ok, why = gw.sufficient(px, py, gwp.get("min_wells", 6), aoi_area) if len(pv) else \
        (False, "no wells with observations in the chosen season")
    report["groundwater"] = {"season": season, "pre_months": pre, "post_months": post,
                             "wells": len(wells), "wells_with_season_data": int(len(pv)),
                             "interpolated": ok, "reason": why, "well_summaries": well_summ}
    if ok:
        e, sp, nd = gw.idw(px, py, pv, gx[gmask], gy[gmask], gwp.get("power", 2.0), max_d)
        depth, depth_spread, depth_dist = (np.full(z.size, np.nan) for _ in range(3))
        depth[gmask], depth_spread[gmask], depth_dist[gmask] = e, sp, nd
        depth, depth_spread, depth_dist = (a.reshape(shp) for a in (depth, depth_spread,
                                                                    depth_dist))
        report["groundwater"]["validation"] = gw.leave_one_out(px, py, pv, gwp.get("power", 2.0))
        report["groundwater"]["method"] = (f"IDW power {gwp.get('power', 2.0)}, no estimate "
                                           f"beyond {max_d:g} m from a well")
    else:
        ctx.warn(f"Groundwater depth not interpolated: {why}")

    infp = p.get("infiltration") or {}
    infil_score = None
    tx = np.array([to_grid.transform(t[0].x, t[0].y)[0] for t in tests])
    ty = np.array([to_grid.transform(t[0].x, t[0].y)[1] for t in tests])
    tv = np.array([t[1] for t in tests], float)
    ok_t, why_t = gw.sufficient(tx, ty, infp.get("min_points", 6), aoi_area) if len(tv) else \
        (False, "no infiltration tests imported")
    report["infiltration_tests"] = {"count": len(tests), "interpolated": ok_t, "reason": why_t}
    test_dist = np.full(shp, np.inf)
    if len(tv):
        _, _, nd = gw.idw(tx, ty, tv, gx[gmask], gy[gmask])
        tmp = np.full(z.size, np.inf)
        tmp[gmask] = nd
        test_dist = tmp.reshape(shp)
    if ok_t:
        e, _, _ = gw.idw(tx, ty, np.log10(np.clip(tv, 0.01, None)), gx[gmask], gy[gmask],
                         2.0, infp.get("max_distance_m", 3000.0))
        rate = np.full(z.size, np.nan)
        rate[gmask] = 10 ** e
        infil_score = gw.permeability_score(rate.reshape(shp))
        report["infiltration_tests"]["validation"] = gw.leave_one_out(
            tx, ty, np.log10(np.clip(tv, 0.01, None)))
        report["infiltration_tests"]["validation"]["units"] = "log10(mm/h)"
    else:
        ctx.warn(f"Infiltration tests not interpolated: {why_t}")

    density_score = None
    if streams:
        smask = rasterize([transform_geom("EPSG:4326", crs, mapping(s)) for s in streams],
                          out_shape=shp, transform=tr, fill=0, all_touched=True).astype(float)
        r = max(1, round(p.get("density_radius_m", 1000) / res))
        frac = ndimage.uniform_filter(smask, size=2 * r + 1, mode="constant")
        dens = frac * 1000 / res  # km of channel per km² (one channel per cell ≈ res m)
        density_score = np.where(valid, 1 - np.clip(dens / p.get("density_max", 5.0), 0, 1),
                                 np.nan)
        report["drainage_density"] = {"radius_m": (2 * r + 1) * res / 2,
                                      "note": "low drainage density scores higher"}

    # ---- layers -------------------------------------------------------------------------
    ctx.progress(0.55, "computing indices")
    weights = {k: {**DEFAULT_WEIGHTS[k], **(p.get("weights", {}).get(k, {}))}
               for k in DEFAULT_WEIGHTS}
    sl = np.where(valid, gw.slope_score(slope_pct, p.get("slope_zero_pct", 20.0)), np.nan)
    infil, infil_meta = gw.weighted_overlay(
        {"soil": soil_score, "slope": sl, "infiltration_tests": infil_score},
        weights["infiltration"])
    recharge, rech_meta = gw.weighted_overlay(
        {"soil": soil_score, "slope": sl, "geology": geology_score,
         "drainage_density": density_score,
         "depth_to_water": gw.depth_storage_score(depth) if depth is not None else None},
        weights["recharge"])
    d_r = gw.depth_rating(depth) if depth is not None else None
    t_r = gw.slope_rating(slope_pct)
    parts = {"D": d_r, "S": soil_media, "T": t_r}
    num, den = np.zeros(shp), np.zeros(shp)
    for k, grid in parts.items():
        if grid is not None:
            ok_c = np.isfinite(grid)
            num += np.where(ok_c, grid * gw.DRASTIC_WEIGHTS[k], 0)
            den += np.where(ok_c, 10 * gw.DRASTIC_WEIGHTS[k], 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        vuln = np.where((den > 0) & valid, num / den, np.nan)
    vuln_used = [k for k, g in parts.items() if g is not None]
    for arr in (infil, recharge):
        arr[~valid] = np.nan

    # ---- survey needs -------------------------------------------------------------------
    ctx.progress(0.7, "identifying survey needs")
    no_well = valid & ((depth_dist > max_d) if depth_dist is not None else True)
    no_soil = valid & ((hsg_grid == 0) if hsg_grid is not None else True)
    no_test = valid & (test_dist > infp.get("max_distance_m", 3000.0))
    priority = valid & (np.nan_to_num(recharge, nan=0) >= 0.6) & (no_well | no_soil | no_test)
    reasons = {"no_groundwater_observation_nearby": no_well, "no_soil_hydrologic_group": no_soil,
               "no_infiltration_test_nearby": no_test, "priority_high_potential_unsurveyed":
               priority}
    survey = []
    for name, m in reasons.items():
        if not m.any():
            continue
        polys = [shape(transform_geom(crs, "EPSG:4326", g)) for g, v in
                 shapes(m.astype("uint8"), mask=m, transform=tr) if v == 1]
        survey.append({"type": "Feature", "geometry": mapping(unary_union(polys)),
                       "properties": {"reason": name,
                                      "area_km2": round(float(m.sum()) * cell_area / 1e6, 4)}})
    report["missing_observations"] = {
        f["properties"]["reason"]: f["properties"]["area_km2"] for f in survey}
    report["missing_observations"]["wells_missing_a_season"] = {
        w: s["years_missing_a_season"] for w, s in well_summ.items() if s["years_missing_a_season"]}

    # ---- write ----------------------------------------------------------------------------
    ctx.progress(0.8, "writing layers")
    grids = {"infiltration_suitability": infil, "recharge_potential_index": recharge,
             "vulnerability_partial_drastic": vuln}
    if depth is not None:
        grids.update(gw_depth_mbgl=depth, gw_depth_spread_m=depth_spread,
                     gw_distance_to_well_m=depth_dist)
    files = {}
    prof = profile | {"dtype": "float32", "nodata": -9999.0, "count": 1, "compress": "deflate"}
    for name, arr in grids.items():
        path = ctx.work_dir / f"{name}.tif"
        with rasterio.open(path, "w", **prof) as dst:
            dst.write(np.where(np.isfinite(arr), arr, -9999.0).astype("float32"), 1)
        files[name] = path
    for name in ("infiltration_suitability", "recharge_potential_index",
                 "vulnerability_partial_drastic"):
        path = ctx.work_dir / f"{name}_class.tif"
        with rasterio.open(path, "w", **(prof | {"dtype": "uint8", "nodata": 0})) as dst:
            dst.write(gw.classify(grids[name]), 1)
        files[f"{name}_class"] = path
    sp = ctx.work_dir / "survey_needs.geojson"
    sp.write_text(json.dumps({"type": "FeatureCollection", "features": survey}))
    files["survey_needs"] = sp

    def stats(arr):
        v = arr[np.isfinite(arr)]
        return {"min": round(float(v.min()), 4), "max": round(float(v.max()), 4),
                "mean": round(float(v.mean()), 4), "valid_cells": int(v.size)} if v.size else {}

    limitations = [
        DISCLAIMER,
        f"Grid resolution {res:g} m; soil and geology polygons are rasterised to it.",
        f"Infiltration factors used: {infil_meta['used']}; missing: {infil_meta['missing']}.",
        f"Recharge factors used: {rech_meta['used']}; missing: {rech_meta['missing']}.",
        f"Vulnerability uses DRASTIC parameters {vuln_used} only (R, A, I, C not included).",
        "Weights and class breaks are configurable planning defaults, not calibrated values.",
    ]
    if demo:
        limitations.append("DEMONSTRATION DATA: inputs include synthetic datasets.")
    produced = {}
    with ctx.session() as db:
        for name, path in files.items():
            fmt = "geojson" if path.suffix == ".geojson" else "geotiff"
            obj = ctx.store.put_file(path, path.name, 4 * 1024**3, area="processed")
            st = stats(grids[name]) if name in grids else (
                {"classes": dict(zip(gw.CLASS_NAMES, np.bincount(
                    gw.classify(grids[name.removesuffix("_class")]).ravel(),
                    minlength=6)[1:].tolist(), strict=True))} if name.endswith("_class")
                else {"features": len(survey)})
            tp = TerrainProduct(
                project_id=ctx.project_id, product_type=name, raster_uri=ctx.store.uri(obj),
                checksum_sha256=obj.sha256, file_format=fmt, crs_epsg=crs.to_epsg(),
                resolution_m=res, units={"gw_depth_mbgl": "m below ground level",
                                         "gw_depth_spread_m": "m", "gw_distance_to_well_m": "m"}
                .get(name, "class 1–5" if name.endswith("_class") else "index 0–1"),
                stats=st, footprint=from_shape(footprint, srid=4326), job_id=ctx.job_id,
                dataset_version_id=dem_ref["dataset_version_id"], origin="model",
                is_demo=demo, created_by_id=ctx.user_id, parameters={"weights": weights},
                limitations=limitations, notes=name.replace("_", " "))
            db.add(tp)
            db.flush()
            produced[name] = str(tp.id)
        summary = {"products": produced, "report": report, "weights": weights,
                   "factors": {"infiltration": {k: v for k, v in infil_meta.items()
                                                if k != "weight_coverage"},
                               "recharge": {k: v for k, v in rech_meta.items()
                                            if k != "weight_coverage"},
                               "vulnerability_drastic": vuln_used},
                   "disclaimer": DISCLAIMER, "limitations": limitations}
        db.add(AnalysisResult(project_id=ctx.project_id, kind="soil_groundwater",
                              params=p, params_hash=params_hash("soil_groundwater", p, inputs),
                              inputs=inputs, result=summary,
                              software=software_versions(), job_id=ctx.job_id,
                              created_by_id=ctx.user_id))
        db.commit()
    return summary
