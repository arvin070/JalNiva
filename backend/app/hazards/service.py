"""M15 hazard screening: gather maps, terrain, flow, land-use and rainfall evidence."""

from collections import defaultdict
from typing import Any

import numpy as np
from geoalchemy2.shape import to_shape
from pyproj import Transformer
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.hazards import screening as hz
from app.hydro import rainfall as rf
from app.ingest.storage import ObjectStore
from app.models.geo import CandidateSite, DatasetVersion, HazardZone
from app.models.hydro import RainfallObservation
from app.models.project import Project
from app.processing import hydrology as hy
from app.processing import terrain
from app.processing.candidates_job import Grid, _job, _products
from app.services.processing_io import gdal_path, input_version
from app.services.runoff import station_series


def screen(db: Session, store: ObjectStore, project: Project, cands: list[CandidateSite],
           p: dict[str, Any]) -> dict[str, Any]:
    cfg = {**hz.DEFAULTS, **{k: v for k, v in (p.get("thresholds") or {}).items()}}
    sources: dict[str, Any] = {}
    flow = _job(db, project.id, p["flow_job_id"], "flow") if p.get("flow_job_id") else None
    dem_id = p.get("dem_version_id") or (flow.outputs["dem"]["dataset_version_id"]
                                          if flow else None)
    dem = model = down = acc = None
    if dem_id:
        dv = input_version(db, project, dem_id, kinds=("dem",), formats=("geotiff",))
        dem = Grid(store.resolve(dv.storage_uri))
        sources["dem_version_id"] = str(dv.id)
    if flow:
        fp = _products(db, flow.id)
        model = hy.load_flow(store.resolve(fp["flow_direction"].raster_uri),
                             store.resolve(fp["flow_accumulation"].raster_uri),
                             store.resolve(dv.storage_uri))
        down = hy.downstream_index(model)
        acc = model.acc
        sources["flow_job_id"] = str(flow.id)
    crs = dem.crs if dem else None
    lulc = None
    if p.get("lulc"):
        lv = input_version(db, project, p["lulc"]["version_id"], kinds=("lulc",),
                           formats=("geotiff",))
        lulc = (Grid(gdal_path(store, lv)), {str(k): v for k, v in p["lulc"]["class_map"].items()})
        sources["lulc_version_id"] = str(lv.id)

    # Hazard maps: zones and the footprints of the map datasets they came from.
    zones, coverage = defaultdict(list), defaultdict(list)
    for z in db.scalars(select(HazardZone).where(or_(HazardZone.project_id == project.id,
                                                     HazardZone.project_id.is_(None)))):
        g = to_shape(z.geom)
        zones[z.hazard_type].append((g, z))
        if z.dataset_version_id:
            v = db.get(DatasetVersion, z.dataset_version_id)
            if v is not None and v.footprint is not None:
                coverage[z.hazard_type].append(to_shape(v.footprint))

    stats = None
    if db.scalar(select(RainfallObservation.id).where(
            RainfallObservation.project_id == project.id).limit(1)):
        try:
            sid, series = station_series(db, project, p.get("station_id"),
                                         p.get("rainfall_dataset_version_id"))
            stats = rf.analyse(series)
            sources["rainfall_station"] = sid
        except ValidationAppError as exc:
            sources["rainfall_note"] = exc.message
    rain = hz.rainfall_hazards(stats, cfg)

    slope = ls = None
    if dem is not None:
        padded = np.pad(dem.a, 1, constant_values=np.nan)
        slope = np.radians(terrain.slope_aspect(padded, dem.res, dem.res)[0])
        if acc is not None:
            ls = hz.ls_factor(acc, slope, dem.res)
    to_m = Transformer.from_crs(4326, crs, always_xy=True) if crs else None

    # Sedimentation: mean LS over each stream candidate's whole catchment.
    sed: dict[str, float] = {}
    if model is not None and ls is not None:
        outs, ids = [], []
        for c in cands:
            if c.structure_type in hz.STREAM:
                pt = to_shape(c.geom)
                cell = hy.to_cell(model, pt.x, pt.y)
                if cell:
                    outs.append(cell[0] * model.shape[1] + cell[1])
                    ids.append(str(c.id))
        if outs:
            uniq = list(dict.fromkeys(outs))
            lab = hy.label_basins(model, uniq, down).ravel()
            lsv = np.where(np.isfinite(ls.ravel()), ls.ravel(), 0)
            s = np.bincount(lab, weights=lsv, minlength=len(uniq) + 1)
            n = np.bincount(lab, minlength=len(uniq) + 1)
            parent = {k: int(lab[down[o]]) if down[o] >= 0 else 0
                      for k, o in enumerate(uniq, start=1)}
            children = defaultdict(list)
            for k, pk in parent.items():
                if pk:
                    children[pk].append(k)
            for cid, o in zip(ids, outs, strict=True):
                k = uniq.index(o) + 1
                stack, tot_s, tot_n = [k], 0.0, 0
                while stack:
                    x = stack.pop()
                    tot_s, tot_n = tot_s + s[x], tot_n + n[x]
                    stack.extend(children.get(x, []))
                sed[cid] = tot_s / max(1, tot_n)

    results = {}
    for c in cands:
        pt = to_shape(c.geom)
        h: dict[str, dict[str, Any]] = {}
        ev: dict[str, list] = {k: [] for k in hz.HAZARDS}
        # maps
        for hazard, types in cfg["map_types"].items():
            hits = [(g, z) for t in types for g, z in zones.get(t, []) if g.intersects(pt)]
            for _, z in hits:
                ev[hazard].append({"type": "authorized_map", "zone_id": str(z.id),
                                   "category": z.severity if z.severity in hz.CATEGORIES
                                   else None, "detail": f"inside mapped {z.hazard_type} zone "
                                   f"(severity {z.severity or 'not given'})",
                                   "dataset_version_id": str(z.dataset_version_id)
                                   if z.dataset_version_id else None})
            if not hits and any(cv.covers(pt) for t in types for cv in coverage.get(t, [])):
                ev[hazard].append({"type": "authorized_map", "category": "low",
                                   "detail": "outside all mapped zones; the map covers this site"})
        xy = to_m.transform(pt.x, pt.y) if to_m else None
        rc = dem.rc(*xy) if dem is not None and xy else None
        if rc is not None and slope is not None:
            r, k = rc
            win = slope[max(0, r - 3): r + 4, max(0, k - 3): k + 4]
            if np.isfinite(win).any():
                deg = float(np.degrees(np.nanmax(win)))
                ev["landslide"].append({"type": "terrain_indicator", "category": hz.up_from(
                    deg, cfg["landslide_slope_deg"]), "detail": f"max slope {deg:.1f}° within "
                    f"{3 * dem.res:g} m"})
            if ls is not None and np.isfinite(ls[r, k]):
                ev["soil_erosion"].append({"type": "terrain_indicator", "category": hz.up_from(
                    float(ls[r, k]), cfg["ls_factor"]),
                    "detail": f"topographic LS factor {float(ls[r, k]):.2f} (Moore & Burch)"})
            if acc is not None:
                thr = p.get("stream_threshold_km2", 0.5) * 1e6 / (dem.res ** 2)
                rad = int(cfg["flood_stream_search_m"] // dem.res)
                a = acc[max(0, r - rad): r + rad + 1, max(0, k - rad): k + rad + 1]
                z = dem.a[max(0, r - rad): r + rad + 1, max(0, k - rad): k + rad + 1]
                stream = (a >= thr) & np.isfinite(z)
                if stream.any():
                    hab = float(dem.a[r, k] - np.nanmin(np.where(stream, z, np.nan)))
                    ev["flood"].append({"type": "terrain_indicator", "category": hz.down_from(
                        max(0.0, hab), cfg["flood_height_above_stream_m"]),
                        "detail": f"{max(0.0, hab):.1f} m above the lowest stream cell within "
                                  f"{cfg['flood_stream_search_m']:g} m"})
                else:
                    ev["flood"].append({"type": "terrain_indicator", "category": "low",
                                        "detail": f"no stream channel within "
                                                  f"{cfg['flood_stream_search_m']:g} m"})
            if down is not None and lulc is not None and c.structure_type in hz.STORAGE:
                g, cmap = lulc
                cell = hy.to_cell(model, pt.x, pt.y)
                if cell:
                    path = hy.trace_downstream(down, cell[0] * model.shape[1] + cell[1],
                                               int(cfg["downstream_distance_m"] // dem.res))
                    built = 0
                    for i in path[1:]:
                        x, y = model.transform * (i % model.shape[1] + 0.5,
                                                  i // model.shape[1] + 0.5)
                        v = g.at(x, y)
                        if np.isfinite(v) and cmap.get(str(int(v))) == "built_up":
                            built += 1
                    ev["downstream_exposure"].append({
                        "type": "terrain_indicator", "category": hz.up_from(
                            built, cfg["downstream_built_cells"]),
                        "detail": f"{built} built-up cells along {len(path) - 1} downstream "
                                  f"cells (≈{(len(path) - 1) * dem.res:g} m)"})
        if str(c.id) in sed:
            ev["sedimentation"].append({"type": "terrain_indicator", "category": hz.up_from(
                sed[str(c.id)], cfg["ls_factor"]), "detail": f"mean upstream LS "
                f"{sed[str(c.id)]:.2f} over the catchment"})
        ev["drought"] += rain["drought"]
        ev["extreme_rainfall"] += rain["extreme_rainfall"]
        for name in hz.HAZARDS:
            if name in ("sedimentation",) and c.structure_type not in hz.STREAM:
                h[name] = {"category": "not_applicable", "status": "not_applicable",
                           "evidence": [], "note": "not a channel structure"}
                continue
            if name == "downstream_exposure" and c.structure_type not in hz.STORAGE:
                h[name] = {"category": "not_applicable", "status": "not_applicable",
                           "evidence": [], "note": "no impounded water"}
                continue
            cat = hz.combine(ev[name])
            unrated_map = any(e["type"] == "authorized_map" and e["category"] is None
                              for e in ev[name])
            h[name] = {"category": cat, "status": "unknown" if cat == "unknown" else "assessed",
                       "evidence": ev[name],
                       **({"note": "inside a mapped zone without severity; treated as "
                                   "unresolved"} if unrated_map else {})}
            if unrated_map and cat in ("unknown", "low"):
                h[name]["category"] = "unknown"
                h[name]["status"] = "unknown"
        status, unresolved, investigations = hz.overall(h)
        results[str(c.id)] = {"candidate_code": c.candidate_code,
                              "structure_type": c.structure_type, "hazards": h,
                              "screening_status": status, "unresolved_hazards": unresolved,
                              "recommended_investigations": investigations}
    summary = {name: {cat: sum(1 for r in results.values() if r["hazards"][name]["category"] == cat)
                      for cat in ("unknown", "low", "moderate", "high", "very_high",
                                  "not_applicable")} for name in hz.HAZARDS}
    return {"candidates": results, "summary": summary, "sources": sources,
            "thresholds": cfg,
            "rule": "Missing evidence gives 'unknown', never 'low'. Screening only; not a "
                    "hazard certification."}
