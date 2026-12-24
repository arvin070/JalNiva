"""M11 job: combine terrain, watershed, drainage, runoff, soil/groundwater and land-use
outputs into screened, scored, separated and clustered candidate sites."""

import json
from collections import Counter, defaultdict
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from geoalchemy2.shape import from_shape, to_shape
from pyproj import Transformer
from rasterio.warp import transform_bounds
from scipy.spatial import cKDTree
from shapely import STRtree
from shapely.geometry import MultiPoint, Point, box, mapping
from shapely.ops import transform as shp_transform
from sqlalchemy import or_, select

from app.core.exceptions import ValidationAppError
from app.hydro.groundwater import depth_storage_score
from app.models.geo import (
    CandidateSite,
    DrainageLine,
    HazardZone,
    Structure,
    TerrainProduct,
    Watershed,
)
from app.models.hydro import AnalysisResult
from app.models.processing import ProcessingJob
from app.models.project import Project
from app.processing import terrain
from app.processing.jobs import JobContext, handler
from app.services.aoi import resolve_aoi
from app.services.processing_io import gdal_path, input_version, version_ref
from app.siting import candidates as cs

LANDUSE_CATEGORIES = ("agriculture", "built_up", "water", "forest", "barren", "other")


class Grid:
    """A raster held in memory for point sampling (products share the DEM grid)."""

    def __init__(self, path) -> None:
        with rasterio.open(path) as ds:
            self.a = ds.read(1).astype("float64")
            if ds.nodata is not None:
                self.a[self.a == ds.nodata] = np.nan
            self.tr, self.crs = ds.transform, ds.crs
            self.res = abs(ds.transform.a)

    def rc(self, x: float, y: float) -> tuple[int, int] | None:
        c, r = ~self.tr * (x, y)
        r, c = int(np.floor(r)), int(np.floor(c))
        return (r, c) if 0 <= r < self.a.shape[0] and 0 <= c < self.a.shape[1] else None

    def at(self, x: float, y: float, window: int = 0, how: str = "value") -> float:
        rc = self.rc(x, y)
        if rc is None:
            return float("nan")
        r, c = rc
        if window == 0:
            return float(self.a[r, c])
        w = self.a[max(0, r - window): r + window + 1, max(0, c - window): c + window + 1]
        if not np.isfinite(w).any():
            return float("nan")
        return float(np.nanmax(w) if how == "max" else np.nanmean(w))


def _job(db, project_id, job_id, job_type):
    j = db.get(ProcessingJob, job_id)
    if j is None or j.project_id != project_id or j.job_type != job_type:
        raise ValidationAppError(f"{job_type}_job_id must be a {job_type} job of this project")
    if j.status != "succeeded":
        raise ValidationAppError(f"The {job_type} job is {j.status}")
    return j


def _products(db, job_id) -> dict[str, TerrainProduct]:
    return {t.product_type: t for t in db.scalars(select(TerrainProduct).where(
        TerrainProduct.job_id == job_id))}


@handler("candidates")
def run(ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    types = p.get("structure_types") or list(cs.TYPE_CODES)
    bad = sorted(set(types) - set(cs.TYPE_CODES))
    if bad:
        raise ValidationAppError(f"Unknown structure types {bad}",
                                 details={"known": list(cs.TYPE_CODES)})
    rules = {t: {**cs.DEFAULT_RULES[t], **(p.get("rules", {}).get(t, {}))} for t in types}
    weights = {t: {**cs.DEFAULT_WEIGHTS[t], **(p.get("weights", {}).get(t, {}))} for t in types}
    sep = {t: float(p.get("min_separation_m", {}).get(t, cs.DEFAULT_SEPARATION_M[t]))
           for t in types}
    warnings: list[str] = []
    sources: dict[str, Any] = {}

    with ctx.session() as db:
        project = db.get(Project, ctx.project_id)
        drainage = _job(db, ctx.project_id, p["drainage_job_id"], "drainage") \
            if p.get("drainage_job_id") else None
        flow = _job(db, ctx.project_id, drainage.params["flow_job_id"], "flow") if drainage \
            else None
        dem_id = p.get("dem_version_id") or (flow.outputs["dem"]["dataset_version_id"]
                                              if flow else None)
        if dem_id is None:
            raise ValidationAppError("Give drainage_job_id or dem_version_id")
        dem_v = input_version(db, project, dem_id, kinds=("dem",), formats=("geotiff",))
        dem_path, is_demo = ctx.store.resolve(dem_v.storage_uri), dem_v.dataset.is_demo
        sources["dem"] = version_ref(dem_v)
        paths: dict[str, Any] = {}
        if flow:
            fp = _products(db, flow.id)
            paths["acc"] = ctx.store.resolve(fp["flow_accumulation"].raster_uri)
            sources["flow_job_id"] = str(flow.id)
        if p.get("terrain_job_id"):
            tp = _products(db, _job(db, ctx.project_id, p["terrain_job_id"], "terrain").id)
            if "valley" in tp:
                paths["valley"] = ctx.store.resolve(tp["valley"].raster_uri)
            sources["terrain_job_id"] = str(p["terrain_job_id"])
        if p.get("groundwater_job_id"):
            gp = _products(db, _job(db, ctx.project_id, p["groundwater_job_id"],
                                    "soil_groundwater").id)
            for key, name in (("recharge", "recharge_potential_index"),
                              ("infiltration", "infiltration_suitability"),
                              ("gw_depth", "gw_depth_mbgl")):
                if name in gp:
                    paths[key] = ctx.store.resolve(gp[name].raster_uri)
            sources["groundwater_job_id"] = str(p["groundwater_job_id"])
        segments = []
        if drainage:
            sources["drainage_job_id"] = str(drainage.id)
            for s in db.scalars(select(DrainageLine).where(DrainageLine.job_id == drainage.id)):
                segments.append({"id": s.id, "order": s.stream_order, "geom": to_shape(s.geom),
                                 "slope": s.channel_slope_pct, "area": s.upstream_area_km2})
        units = []
        if p.get("watershed_job_id"):
            _job(db, ctx.project_id, p["watershed_job_id"], "watersheds")
            for w in db.scalars(select(Watershed).where(Watershed.job_id == p["watershed_job_id"])):
                g = w.incremental_geom if w.incremental_geom is not None else w.geom
                units.append({"id": w.id, "code": w.code, "geom": to_shape(g),
                              "complete": w.is_complete})
            sources["watershed_job_id"] = str(p["watershed_job_id"])
        runoff: dict[str, float] = {}
        if p.get("runoff_result_id"):
            r = db.get(AnalysisResult, p["runoff_result_id"])
            if r is None or r.project_id != ctx.project_id or not r.kind.startswith("runoff_"):
                raise ValidationAppError("runoff_result_id must be a runoff result of this project")
            for u in r.result.get("units", []):
                if "runoff_mm" in u:
                    runoff[u["id"]] = float(u["runoff_mm"])
                elif u.get("years"):
                    yrs = [y["runoff_mm"] for y in u["years"].values()]
                    runoff[u["id"]] = float(np.median(yrs))  # seasonal: median year
            sources["runoff_result_id"] = str(r.id)
            sources["runoff_kind"] = r.kind
        lulc = None
        if p.get("lulc"):
            lv = input_version(db, project, p["lulc"]["version_id"], kinds=("lulc",))
            cmap = {str(k): v for k, v in p["lulc"].get("class_map", {}).items()}
            badcat = sorted({v for v in cmap.values()} - set(LANDUSE_CATEGORIES))
            if badcat:
                raise ValidationAppError(f"Unknown land-use categories {badcat}",
                                         details={"categories": LANDUSE_CATEGORIES})
            lulc = {"path": gdal_path(ctx.store, lv), "format": lv.file_format, "map": cmap,
                    "field": p["lulc"].get("field", "class")}
            sources["lulc"] = version_ref(lv)
        hazards = [(to_shape(h.geom), h.hazard_type, h.severity) for h in db.scalars(
            select(HazardZone).where(or_(HazardZone.project_id == ctx.project_id,
                                         HazardZone.project_id.is_(None))))]
        existing = [to_shape(s.footprint if s.footprint is not None else s.geom)
                    for s in db.scalars(select(Structure).where(
                        Structure.project_id == ctx.project_id,
                        Structure.lifecycle.in_(("existing", "completed", "under_construction"))))]
        aoi, aoi_meta = resolve_aoi(db, project, p.get("aoi") or {"type": "none"})

    ctx.progress(0.1, "loading layers")
    dem = Grid(dem_path)
    crs = dem.crs
    to_m = Transformer.from_crs(4326, crs, always_xy=True)
    to_ll = Transformer.from_crs(crs, 4326, always_xy=True)

    def m(g):
        return shp_transform(lambda x, y, z=None: to_m.transform(x, y), g)

    padded = np.pad(dem.a, 1, constant_values=np.nan)
    slope = terrain.slope_aspect(padded, dem.res, dem.res)[1]
    grids = {k: Grid(v) for k, v in paths.items()}
    cell_km2 = dem.res * dem.res / 1e6
    seg_m = [(s, m(s["geom"])) for s in segments]
    stream_tree = None
    if seg_m:
        pts = [pt for _, line in seg_m for pt in
               (line.interpolate(d) for d in np.arange(0, line.length + 1e-9, dem.res))]
        stream_tree = cKDTree(np.array([[q.x, q.y] for q in pts]))
    unit_m = [(u, m(u["geom"])) for u in units]
    unit_tree = STRtree([g for _, g in unit_m]) if unit_m else None
    haz_m = [(m(g), t, s) for g, t, s in hazards]
    haz_tree = STRtree([g for g, _, _ in haz_m]) if haz_m else None
    buffer_m = float(p.get("existing_structure_buffer_m", 200.0))
    exist_m = [m(g).buffer(buffer_m) for g in existing]
    exist_tree = STRtree(exist_m) if exist_m else None
    aoi_m = m(aoi) if aoi is not None else None
    max_runoff = max(runoff.values()) if runoff else None
    excl_sev = set(p.get("hazard_exclude_severities", ["high", "very_high"]))
    lulc_vec = None
    if lulc and lulc["format"] != "geotiff":
        lulc_vec = gpd.read_file(lulc["path"], engine="pyogrio").to_crs(crs)
        if lulc["field"] not in lulc_vec.columns:
            raise ValidationAppError(f"LULC layer has no field '{lulc['field']}'")
    lulc_grid = Grid(lulc["path"]) if lulc and lulc["format"] == "geotiff" else None
    unmapped: Counter = Counter()

    def landuse(x, y) -> str | None:
        if lulc is None:
            return None
        if lulc_grid is not None:
            v = lulc_grid.at(x, y)
            if not np.isfinite(v):
                return None
            key = str(int(v)) if float(v).is_integer() else str(v)
        else:
            hit = lulc_vec[lulc_vec.contains(Point(x, y))]
            if hit.empty:
                return None
            key = str(hit.iloc[0][lulc["field"]])
        cat = lulc["map"].get(key)
        if cat is None:
            unmapped[key] += 1
        return cat

    def common(c: cs.Candidate) -> str | None:
        """Shared evidence + constraint checks; returns an exclusion reason or None."""
        x, y = c.x, c.y
        if aoi_m is not None and not aoi_m.contains(Point(x, y)):
            return "outside_area_of_interest"
        z = dem.at(x, y)
        if not np.isfinite(z):
            return "no_dem_data"
        ev = c.evidence
        ev["elevation_m"] = round(z, 2)
        rc = dem.rc(x, y)
        ev["terrain_slope_pct"] = round(float(slope[rc]), 3) if np.isfinite(slope[rc]) else None
        for key in ("recharge", "infiltration", "gw_depth", "valley"):
            if key in grids:
                v = grids[key].at(x, y)
                ev[key] = round(v, 4) if np.isfinite(v) else None
        if stream_tree is not None:
            ev["distance_to_stream_m"] = round(float(stream_tree.query([x, y])[0]), 1)
        if unit_tree is not None:
            hits = [unit_m[i] for i in unit_tree.query(Point(x, y), predicate="intersects")]
            if hits:
                u = hits[0][0]
                ev["watershed"] = {"id": str(u["id"]), "code": u["code"]}
                if not u["complete"]:
                    c.flags.append("catchment_incomplete")
                if str(u["id"]) in runoff:
                    ev["runoff_mm"] = round(runoff[str(u["id"])], 2)
            else:
                c.flags.append("no_watershed_association")
        lu = landuse(x, y)
        ev["landuse"] = lu
        r = rules[c.structure_type]
        if lu is not None:
            if lu in r.get("excluded_landuse", []):
                return f"landuse_{lu}"
            if r.get("allowed_landuse") and lu not in r["allowed_landuse"]:
                return f"landuse_{lu}"
        if haz_tree is not None:
            for i in haz_tree.query(Point(x, y), predicate="intersects"):
                _, ht, sev = haz_m[i]
                if sev in excl_sev:
                    return f"hazard_{ht}_{sev}"
                c.flags.append(f"in_hazard_zone:{ht}:{sev or 'unrated'}")
        if exist_tree is not None and len(exist_tree.query(Point(x, y), predicate="intersects")):
            return "near_existing_structure"
        c.flags.append("land_status_unverified")
        if is_demo:
            c.flags.append("demonstration_data")
        return None

    def factors(c: cs.Candidate) -> None:
        ev, r, f = c.evidence, rules[c.structure_type], c.factors
        s = ev.get("channel_slope_pct", ev.get("terrain_slope_pct"))
        if s is not None:
            f["slope"] = cs.slope_fit(s, r["slope_pct"], r["optimal_slope_pct"])
        if ev.get("upstream_area_km2") is not None and "upstream_area_km2" in r:
            f["upstream_area"] = cs.range_fit(ev["upstream_area_km2"], r["upstream_area_km2"])
        if ev.get("runoff_mm") is not None and max_runoff:
            f["runoff"] = ev["runoff_mm"] / max_runoff
        if ev.get("recharge") is not None:
            f["recharge"] = ev["recharge"]
        if ev.get("infiltration") is not None:
            f["infiltration"] = ev["infiltration"]
            f["low_infiltration"] = 1 - ev["infiltration"]
        if ev.get("valley") is not None:
            f["valley"] = ev["valley"]
        if ev.get("gw_depth") is not None:
            f["gw_storage"] = float(depth_storage_score(np.array([ev["gw_depth"]]))[0])

    excluded: dict[str, Counter] = defaultdict(Counter)
    raw: dict[str, list[cs.Candidate]] = defaultdict(list)

    # ---- stream-based ---------------------------------------------------------------------
    ctx.progress(0.25, "stream-based candidates")
    spacing = float(p.get("stream_spacing_m", 250.0))
    stream_types = [t for t in types if cs.METHOD[t] == "stream"]
    if stream_types and not seg_m:
        warnings.append("No drainage job: stream-based types were skipped")
    for (s, line) in seg_m:
        for d in np.arange(spacing / 2, line.length, spacing):
            q = line.interpolate(d)
            for t in stream_types:
                r = rules[t]
                c = cs.Candidate(t, "stream", q.x, q.y, key=f"{s['id']}:{d:.0f}:{t}")
                c.evidence.update(stream_order=s["order"], channel_slope_pct=s["slope"],
                                  segment_id=str(s["id"]), position_along_segment_m=round(d, 1))
                acc = grids["acc"].at(q.x, q.y, window=1, how="max") if "acc" in grids \
                    else float("nan")
                c.evidence["upstream_area_km2"] = round(acc * cell_km2, 4) \
                    if np.isfinite(acc) else s["area"]
                if s["order"] not in r["orders"]:
                    excluded[t]["stream_order"] += 1
                    continue
                if s["slope"] is None or not (r["slope_pct"][0] <= s["slope"] <= r["slope_pct"][1]):
                    excluded[t]["channel_slope"] += 1
                    continue
                a = c.evidence["upstream_area_km2"]
                if a is None or not (r["upstream_area_km2"][0] <= a <= r["upstream_area_km2"][1]):
                    excluded[t]["upstream_area"] += 1
                    continue
                why = common(c)
                if why:
                    excluded[t][why] += 1
                    continue
                ev = c.evidence
                if t == "percolation_tank":
                    if ev.get("recharge") is not None and ev["recharge"] < r["min_recharge_index"]:
                        excluded[t]["recharge_potential_low"] += 1
                        continue
                    if ev.get("infiltration") is not None and \
                            ev["infiltration"] < r["min_infiltration_index"]:
                        excluded[t]["infiltration_low"] += 1
                        continue
                c.evidence["drainage_line_id"] = str(s["id"])
                factors(c)
                raw[t].append(c)

    # ---- area-based -----------------------------------------------------------------------
    ctx.progress(0.5, "area-based candidates")
    aspace = float(p.get("area_spacing_m", 150.0))
    area_types = [t for t in types if cs.METHOD[t] == "area"]
    if area_types:
        h, w = dem.a.shape
        step = max(1, round(aspace / dem.res))
        if "recharge_structure" in area_types and "recharge" not in grids:
            warnings.append("recharge_structure skipped: no groundwater job "
                            "(recharge potential layer) was given")
            area_types.remove("recharge_structure")
        if "farm_pond" in area_types and "infiltration" not in grids:
            warnings.append("farm_pond: no infiltration layer; the low-permeability rule "
                            "was not applied")
        for r_ in range(step // 2, h, step):
            for c_ in range(step // 2, w, step):
                if not np.isfinite(dem.a[r_, c_]):
                    continue
                x, y = dem.tr * (c_ + 0.5, r_ + 0.5)
                for t in area_types:
                    r = rules[t]
                    sl = slope[r_, c_]
                    if not np.isfinite(sl) or not (r["slope_pct"][0] <= sl <= r["slope_pct"][1]):
                        excluded[t]["terrain_slope"] += 1
                        continue
                    c = cs.Candidate(t, "area", x, y, key=f"{r_}:{c_}:{t}")
                    why = common(c)
                    if why:
                        excluded[t][why] += 1
                        continue
                    ev = c.evidence
                    if t == "farm_pond":
                        if ev.get("infiltration") is not None and \
                                ev["infiltration"] > r["max_infiltration_index"]:
                            excluded[t]["infiltration_too_high"] += 1
                            continue
                        if ev.get("distance_to_stream_m") is not None and \
                                ev["distance_to_stream_m"] < r["min_stream_distance_m"]:
                            excluded[t]["on_stream_channel"] += 1
                            continue
                    if t == "recharge_structure":
                        if ev.get("recharge") is None or ev["recharge"] < r["min_recharge_index"]:
                            excluded[t]["recharge_potential_low"] += 1
                            continue
                        if ev.get("gw_depth") is not None and ev["gw_depth"] < r["min_gw_depth_m"]:
                            excluded[t]["groundwater_too_shallow"] += 1
                            continue
                    factors(c)
                    raw[t].append(c)
    if unmapped:
        raise ValidationAppError("LULC classes without a land-use category",
                                 details={"unmapped_samples": dict(unmapped)})

    # ---- score, separate, dedupe, cluster -----------------------------------------------
    ctx.progress(0.7, "scoring and spacing")
    limit = int(p.get("max_candidates_per_type", 500))
    kept: list[cs.Candidate] = []
    separation_dropped = {}
    for t in types:
        for c in raw[t]:
            cs.score(c, weights[t])
        k, dropped = cs.enforce_separation(raw[t], sep[t], limit)
        separation_dropped[t] = dropped
        kept.extend(k)
    kept, deduped = cs.dedupe_across_types(kept, float(p.get("dedupe_distance_m", 50.0)))
    clusters = cs.cluster(kept, float(p.get("cluster_distance_m", 600.0)))
    kept.sort(key=lambda c: (c.structure_type, -(c.score or 0), c.key))

    ctx.progress(0.85, "storing candidates")
    counters: Counter = Counter()
    features = []
    with ctx.session() as db:
        for c in kept:
            counters[c.structure_type] += 1
            code = f"{cs.TYPE_CODES[c.structure_type]}-{counters[c.structure_type]:04d}"
            lon, lat = to_ll.transform(c.x, c.y)
            ev = {**c.evidence, "alternatives": c.alternatives, "sources": sources}
            ws = ev.get("watershed", {}).get("id")
            row = CandidateSite(
                project_id=ctx.project_id, job_id=ctx.job_id, candidate_code=code,
                name=code, structure_type=c.structure_type, method=c.method,
                status="proposed", suitability_score=c.score, confidence=c.confidence,
                rationale=ev, indicators={"preliminary_suitability": c.score,
                                          "confidence": c.confidence,
                                          "factors": ev["indicator"]["factors_used"],
                                          "missing": ev["indicator"]["factors_missing"]},
                flags=sorted(set(c.flags)), cluster_code=c.cluster, watershed_id=ws,
                drainage_line_id=ev.get("drainage_line_id"),
                elevation_m=ev.get("elevation_m"), origin="model", is_demo=is_demo,
                dataset_version_id=sources["dem"]["dataset_version_id"],
                created_by_id=ctx.user_id, geom=from_shape(Point(lon, lat), srid=4326),
                notes=cs.NOTE)
            db.add(row)
            db.flush()
            features.append({"type": "Feature", "id": str(row.id),
                             "geometry": {"type": "Point", "coordinates": [lon, lat]},
                             "properties": {"candidate_code": code,
                                            "structure_type": c.structure_type,
                                            "method": c.method, "score": c.score,
                                            "confidence": c.confidence, "cluster": c.cluster,
                                            "watershed": ev.get("watershed", {}).get("code"),
                                            "flags": sorted(set(c.flags))}})
        cluster_feats = []
        for code in clusters:
            members_xy = [(c.x, c.y) for c in kept if c.cluster == code]
            hull = MultiPoint(members_xy).convex_hull.buffer(float(p.get("cluster_buffer_m", 100)))
            hull_ll = shp_transform(lambda x, y, z=None: to_ll.transform(x, y), hull)
            types_in = Counter(c.structure_type for c in kept if c.cluster == code)
            cluster_feats.append({"type": "Feature", "geometry": mapping(hull_ll),
                                  "properties": {"cluster": code, "candidates": len(members_xy),
                                                 "types": dict(types_in)}})
        with rasterio.open(dem_path) as src:
            fp = box(*transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=21))
        layer_ids = {}
        for name, fc in (("candidate_sites", features), ("candidate_clusters", cluster_feats)):
            path = ctx.work_dir / f"{name}.geojson"
            path.write_text(json.dumps({"type": "FeatureCollection", "features": fc}))
            obj = ctx.store.put_file(path, path.name, 1024**3, area="processed")
            tp = TerrainProduct(project_id=ctx.project_id, product_type=name,
                                raster_uri=ctx.store.uri(obj), checksum_sha256=obj.sha256,
                                file_format="geojson", crs_epsg=crs.to_epsg(),
                                resolution_m=dem.res, units="vector",
                                stats={"features": len(fc)}, footprint=from_shape(fp, srid=4326),
                                job_id=ctx.job_id, dataset_version_id=sources["dem"][
                                    "dataset_version_id"], origin="model", is_demo=is_demo,
                                created_by_id=ctx.user_id, parameters={}, limitations=[cs.NOTE],
                                notes=name.replace("_", " "))
            db.add(tp)
            db.flush()
            layer_ids[name] = str(tp.id)
        db.commit()
    for w in warnings:
        ctx.warn(w)
    return {"candidates": dict(counters), "total": len(kept),
            "generated_before_spacing": {t: len(raw[t]) for t in types},
            "excluded": {t: dict(v) for t, v in excluded.items()},
            "removed_by_min_separation": separation_dropped, "removed_as_duplicates": deduped,
            "clusters": len(clusters), "rules": rules, "weights": weights,
            "min_separation_m": sep, "sources": sources, "aoi": aoi_meta,
            "layers": layer_ids, "note": cs.NOTE}

