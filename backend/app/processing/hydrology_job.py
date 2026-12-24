"""M07 jobs: flow modelling ("flow") and watershed delineation ("watersheds")."""

from collections import defaultdict
from typing import Any

import numpy as np
import rasterio
from geoalchemy2.shape import from_shape
from rasterio.features import shapes
from rasterio.warp import transform_bounds, transform_geom
from scipy import ndimage
from shapely import make_valid
from shapely.geometry import MultiPolygon, Point, Polygon, box, shape
from shapely.ops import unary_union
from sqlalchemy import select

from app.core.exceptions import ValidationAppError
from app.models.geo import TerrainProduct, Watershed, WatershedLink
from app.models.processing import ProcessingJob
from app.models.project import Project
from app.processing import hydrology as hy
from app.processing.jobs import JobContext, handler
from app.services.processing_io import input_version, version_ref

FLOW_PRODUCTS = ("conditioned_dem", "flow_direction", "flow_accumulation")
OUTLET_BUFFER = 3  # cells around an outlet ignored by the completeness check


@handler("flow")
def run_flow(ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    with ctx.session() as db:
        project = db.get(Project, ctx.project_id)
        v = input_version(db, project, p["dem_version_id"], kinds=("dem",),
                          formats=("geotiff",))
        dem_path, dem_ref, is_demo = ctx.store.resolve(v.storage_uri), version_ref(v), \
            v.dataset.is_demo
    ctx.progress(0.1, "conditioning DEM", "fill pits → fill depressions → resolve flats")
    model, stats = hy.build_flow_model(dem_path, ctx.settings.max_hydrology_cells)
    ctx.progress(0.6, "writing flow rasters")
    files = hy.write_flow_products(model, ctx.work_dir)
    if stats["conditioning_fraction"] > 0.05:
        ctx.warn(f"Depression filling raised {stats['conditioning_fraction']:.1%} of cells; "
                 "check for artefacts (bridges, culverts, data voids) in the DEM")
    if stats["interior_void_cells"]:
        ctx.warn(f"{stats['interior_void_cells']} NoData cells form voids inside the DEM; "
                 "flow around them is unreliable (fill them in preprocessing if small)")
    if stats["no_flow_cells"]:
        ctx.warn(f"{stats['no_flow_cells']} valid cells have no flow direction after "
                 "conditioning")
    res = abs(model.transform.a)
    with rasterio.open(dem_path) as src:
        footprint = box(*transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=21))
        epsg = src.crs.to_epsg()
    out = {}
    with ctx.session() as db:
        for name, path in files.items():
            obj = ctx.store.put_file(path, path.name, 10 * 1024**3, area="processed")
            tp = TerrainProduct(
                project_id=ctx.project_id, product_type=name, raster_uri=ctx.store.uri(obj),
                checksum_sha256=obj.sha256, crs_epsg=epsg, resolution_m=res,
                units={"conditioned_dem": "m", "flow_direction": "D8 code",
                       "flow_accumulation": "cells (× cell area for upstream area)"}[name],
                stats={"conditioning": stats} if name == "conditioned_dem" else
                {"max": float(model.acc.max()) if name == "flow_accumulation" else None},
                footprint=from_shape(footprint, srid=4326), job_id=ctx.job_id,
                dataset_version_id=dem_ref["dataset_version_id"], origin="model",
                is_demo=is_demo, created_by_id=ctx.user_id, parameters={},
                limitations=["D8 routes all flow to one neighbour; divergent flow on "
                             "hillslopes and fans is not represented.",
                             "Depression filling assumes every closed depression is a DEM "
                             "artefact; real tanks and ponds are filled too."],
                notes=f"Hydrological {name.replace('_', ' ')}")
            db.add(tp)
            db.flush()
            out[name] = str(tp.id)
        db.commit()
    return {"dem": dem_ref, "products": out, "conditioning": stats,
            "cell_area_m2": model.cell_area_m2, "resolution_m": res}


def flow_inputs(db, project_id, flow_job_id) -> dict[str, Any]:
    job = db.get(ProcessingJob, flow_job_id)
    if job is None or job.project_id != project_id or job.job_type != "flow":
        raise ValidationAppError("flow_job_id must be a flow job of this project")
    if job.status != "succeeded":
        raise ValidationAppError(f"Flow job is {job.status}")
    rows = {t.product_type: t for t in db.scalars(select(TerrainProduct).where(
        TerrainProduct.job_id == job.id))}
    missing = [n for n in FLOW_PRODUCTS if n not in rows]
    if missing:
        raise ValidationAppError(f"Flow job outputs missing: {missing}")
    return {"job": job, "rows": rows, "dem_version_id": job.outputs["dem"]["dataset_version_id"],
            "dem_ref": job.outputs["dem"], "is_demo": rows["flow_direction"].is_demo}


def _polys_by_label(labels: np.ndarray, transform, crs) -> dict[int, MultiPolygon]:
    parts: dict[int, list] = defaultdict(list)
    for geom, val in shapes(labels.astype("int32"), mask=labels > 0, transform=transform):
        parts[int(val)].append(shape(transform_geom(crs, "EPSG:4326", geom)))
    out = {}
    for k, ps in parts.items():
        g = make_valid(unary_union(ps))
        polys = [x for x in getattr(g, "geoms", [g]) if isinstance(x, Polygon)]
        out[k] = MultiPolygon(polys)
    return out


@handler("watersheds")
def run_watersheds(ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    with ctx.session() as db:
        fi = flow_inputs(db, ctx.project_id, p["flow_job_id"])
        project = db.get(Project, ctx.project_id)
        dem_v = input_version(db, project, fi["dem_version_id"])
        paths = {n: ctx.store.resolve(fi["rows"][n].raster_uri) for n in FLOW_PRODUCTS}
        dem_path = ctx.store.resolve(dem_v.storage_uri)
        is_demo = fi["is_demo"]

    ctx.progress(0.05, "loading flow model")
    model = hy.load_flow(paths["flow_direction"], paths["flow_accumulation"], dem_path)
    with rasterio.open(paths["conditioned_dem"]) as c:
        cond = c.read(1).astype("float64")
    raised = np.where(model.valid, cond - model.dem, 0.0) > 1e-6
    res, cell_area = abs(model.transform.a), model.cell_area_m2
    km2 = 1e6 / cell_area  # cells per km²
    down = hy.downstream_index(model)

    # ---- outlets --------------------------------------------------------------------
    outlets: list[dict[str, Any]] = []
    snap_dist = p.get("snap_distance_m", 3 * res)
    snap_min_cells = p.get("snap_min_area_km2", 0.05) * km2
    if p.get("outlets"):
        for i, o in enumerate(p["outlets"]):
            cell = hy.to_cell(model, o["lon"], o["lat"])
            if cell is None:
                raise ValidationAppError(f"Outlet {i + 1} is outside the DEM or on NoData",
                                         details=o)
            r, c, dist, snapped = hy.snap(model, *cell, snap_dist, snap_min_cells)
            outlets.append({"idx": r * model.shape[1] + c, "kind": "user",
                            "name": o.get("name") or f"Outlet {i + 1}",
                            "requested": [o["lon"], o["lat"]], "snapped": snapped,
                            "snap_distance_m": round(dist, 2)})
    else:
        for idx in hy.terminal_outlets(model, down, p.get("basin_min_area_km2", 1.0) * km2,
                                       p.get("max_basins", 20)):
            outlets.append({"idx": idx, "kind": "basin", "snapped": False,
                            "snap_distance_m": 0.0})
        if not outlets:
            raise ValidationAppError("No basin outlet drains at least basin_min_area_km2; "
                                     "lower the threshold")
    if p.get("subwatersheds"):
        sub_cells = p.get("sub_min_area_km2", 0.5) * km2
        for idx in hy.junction_outlets(model, down, sub_cells, p.get("max_subwatersheds", 200)):
            outlets.append({"idx": idx, "kind": "sub", "snapped": False, "snap_distance_m": 0.0})
    seen: dict[int, dict] = {}
    for o in outlets:
        seen.setdefault(o["idx"], o)
    outlets = list(seen.values())
    if len(outlets) > 1000:
        raise ValidationAppError("More than 1000 outlets; raise the area thresholds")

    ctx.progress(0.25, "labelling catchments", f"{len(outlets)} outlets")
    labels = hy.label_basins(model, [o["idx"] for o in outlets], down)
    flat_labels = labels.ravel()
    n = len(outlets)
    parent = {}
    for k, o in enumerate(outlets, start=1):
        d = down[o["idx"]]
        parent[k] = int(flat_labels[d]) if d >= 0 and flat_labels[d] != 0 else 0
    children: dict[int, list[int]] = defaultdict(list)
    for k, pk in parent.items():
        if pk:
            children[pk].append(k)

    def subtree(k: int) -> list[int]:
        out, stack = [], [k]
        while stack:
            x = stack.pop()
            out.append(x)
            stack.extend(children.get(x, []))
        return out

    # ---- statistics ------------------------------------------------------------------
    idx = np.arange(1, n + 1)
    inc_cells = np.bincount(flat_labels, minlength=n + 1)
    z = np.where(model.valid, model.dem, np.nan)
    zl = np.where(np.isfinite(z), z, 0.0)
    has = np.isfinite(z)
    z_min = ndimage.minimum(np.where(has, z, np.inf), labels, idx)
    z_max = ndimage.maximum(np.where(has, z, -np.inf), labels, idx)
    z_sum = ndimage.sum(zl, labels, idx)
    z_cnt = ndimage.sum(has, labels, idx)
    raised_cnt = ndimage.sum(raised, labels, idx)
    # Inflow-possible boundary: catchment cells on the DEM edge or next to NoData whose
    # water stays in the DEM (their own flow does not exit there) — terrain beyond them
    # could drain in. Cells within OUTLET_BUFFER cells of an outlet are excluded.
    edge = np.zeros(model.shape, bool)
    edge[0, :] = edge[-1, :] = edge[:, 0] = edge[:, -1] = True
    near_nodata = ndimage.binary_dilation(~model.valid) & model.valid
    exits = (down < 0).reshape(model.shape)
    boundary = (edge | near_nodata) & model.valid & ~exits
    rows_n, cols_n = model.shape
    for o in outlets:
        orow, ocol = divmod(o["idx"], cols_n)
        boundary[max(0, orow - OUTLET_BUFFER):orow + OUTLET_BUFFER + 1,
                 max(0, ocol - OUTLET_BUFFER):ocol + OUTLET_BUFFER + 1] = False
    boundary_cnt = ndimage.sum(boundary, labels, idx)

    ctx.progress(0.5, "vectorising boundaries")
    inc_polys = _polys_by_label(labels, model.transform, model.crs)
    sub_min_flag = p.get("min_cells_warning", 30)

    by_k: dict[int, Watershed] = {}
    with ctx.session() as db:
        if p.get("replace_previous", False):
            # Earlier delineations from the same flow model are replaced; others are kept.
            for old in db.scalars(select(Watershed).where(
                    Watershed.project_id == ctx.project_id, Watershed.origin == "model",
                    Watershed.drainage_meta["flow_job_id"].astext == str(p["flow_job_id"]))):
                db.delete(old)
            db.flush()
        for k, o in enumerate(outlets, start=1):
            tree = subtree(k)
            tot_cells = int(sum(inc_cells[t] for t in tree))
            bnd = int(sum(boundary_cnt[t - 1] for t in tree))
            raised_frac = float(sum(raised_cnt[t - 1] for t in tree)) / max(1, tot_cells)
            flags = []
            if bnd:
                flags.append({"code": "incomplete_catchment", "cells": bnd,
                              "message": f"{bnd} cells lie on the DEM edge or next to NoData; "
                                         "the true catchment may extend beyond the DEM"})
            if near_nodata.flat[o["idx"]] and o["kind"] != "basin":
                flags.append({"code": "dem_boundary_error",
                              "message": "Outlet is next to NoData (a DEM void or the sea "
                                         "edge); check the DEM around it"})
            if o["kind"] == "user" and not o["snapped"]:
                flags.append({"code": "outlet_not_on_stream",
                              "message": f"No cell within {snap_dist:g} m drains "
                                         f"{p.get('snap_min_area_km2', 0.05)} km²; the outlet "
                                         "was not moved and may sit on a hillslope"})
            if o["snap_distance_m"] > 2 * res:
                flags.append({"code": "outlet_moved", "distance_m": o["snap_distance_m"],
                              "message": f"Outlet moved {o['snap_distance_m']:.0f} m to the "
                                         "nearest high-accumulation cell; confirm in the field"})
            if raised_frac > 0.10:
                flags.append({"code": "heavy_conditioning", "fraction": round(raised_frac, 3),
                              "message": f"{raised_frac:.0%} of cells were raised by depression "
                                         "filling; flow paths here are uncertain"})
            if tot_cells < sub_min_flag:
                flags.append({"code": "very_small_catchment",
                              "message": f"Only {tot_cells} cells; area is poorly resolved"})
            total_geom = make_valid(unary_union(
                [pp for t in tree for pp in inc_polys.get(t, MultiPolygon()).geoms]))
            total_geom = MultiPolygon([g for g in getattr(total_geom, "geoms", [total_geom])
                                       if isinstance(g, Polygon)])
            r, c = divmod(o["idx"], model.shape[1])
            lon, lat = hy.cell_lonlat(model, r, c)
            zs = [(z_min[t - 1], z_max[t - 1], z_sum[t - 1], z_cnt[t - 1]) for t in tree]
            cnt = sum(x[3] for x in zs)
            prefix = {"user": "O", "basin": "B", "sub": "S"}[o["kind"]]
            w = Watershed(
                project_id=ctx.project_id, job_id=ctx.job_id, origin="model", is_demo=is_demo,
                created_by_id=ctx.user_id, dataset_version_id=fi["dem_version_id"],
                name=o.get("name") or f"{prefix}-{k:03d}", code=f"{prefix}-{k:03d}",
                level={"user": "catchment", "basin": "basin", "sub": "sub-watershed"}[o["kind"]],
                geom=from_shape(total_geom, srid=4326) if not total_geom.is_empty else None,
                incremental_geom=from_shape(inc_polys[k], srid=4326) if k in inc_polys else None,
                outlet=from_shape(Point(lon, lat), srid=4326),
                area_m2=round(float(model.acc.flat[o["idx"]]) * cell_area, 1),
                incremental_area_m2=round(float(inc_cells[k]) * cell_area, 1),
                cell_count=tot_cells, is_complete=not bnd, flags=flags,
                elevation_stats={"min_m": round(min(x[0] for x in zs), 3),
                                 "max_m": round(max(x[1] for x in zs), 3),
                                 "mean_m": round(sum(x[2] for x in zs) / max(1, cnt), 3),
                                 "relief_m": round(max(x[1] for x in zs) - min(x[0] for x in zs),
                                                   3),
                                 "outlet_m": round(float(model.dem.flat[o["idx"]]), 3)},
                drainage_meta={
                    "flow_job_id": str(p["flow_job_id"]), "dem": fi["dem_ref"],
                    "d8_encoding": "N=64,NE=128,E=1,SE=2,S=4,SW=8,W=16,NW=32",
                    "outlet_kind": o["kind"], "outlet_cell": [r, c],
                    "outlet_accumulation_cells": float(model.acc.flat[o["idx"]]),
                    "upstream_area_km2": round(float(model.acc.flat[o["idx"]]) / km2, 4),
                    "requested_outlet": o.get("requested"), "snapped": o["snapped"],
                    "snap_distance_m": o["snap_distance_m"], "cell_area_m2": cell_area,
                    "depression_filled_fraction": round(raised_frac, 4),
                    "area_method": "cell count × cell area in the DEM's projected CRS"},
            )
            if w.geom is None:
                continue
            db.add(w)
            by_k[k] = w
        db.flush()
        rows = list(by_k.values())
        for k, pk in parent.items():
            if pk and k in by_k and pk in by_k:
                by_k[k].parent_id = by_k[pk].id
                db.add(WatershedLink(upstream_id=by_k[k].id, downstream_id=by_k[pk].id,
                                     project_id=ctx.project_id, job_id=ctx.job_id))
        db.commit()
        summary = [{"id": str(w.id), "code": w.code, "level": w.level,
                    "area_km2": round(w.area_m2 / 1e6, 4), "is_complete": w.is_complete,
                    "flags": [f["code"] for f in w.flags],
                    "parent_id": str(w.parent_id) if w.parent_id else None} for w in rows]
    incomplete = sum(1 for s in summary if not s["is_complete"])
    if incomplete:
        ctx.warn(f"{incomplete} of {len(summary)} catchments touch the DEM edge or NoData")
    unassigned = int((flat_labels == 0).sum() - (~model.valid).sum())
    return {"watersheds": summary, "outlets": len(outlets),
            "unassigned_cells": unassigned, "dem": fi["dem_ref"],
            "flow_job_id": str(p["flow_job_id"])}
