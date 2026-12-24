"""M06 terrain job: DEM version in, terrain products (GeoTIFF/GeoJSON) out."""

from typing import Any

import rasterio
from geoalchemy2.shape import from_shape
from rasterio.warp import transform_bounds
from shapely.geometry import box

from app.core.exceptions import ValidationAppError
from app.models.geo import DatasetVersion, TerrainProduct
from app.models.project import Project
from app.processing import terrain
from app.processing.jobs import JobContext, handler
from app.services.processing_io import input_version, version_ref

PRODUCTS: dict[str, tuple[str, str]] = {
    "elevation": ("m", "Elevation"),
    "slope_deg": ("degrees", "Slope (degrees, Horn 3×3)"),
    "slope_pct": ("percent", "Slope (percent rise)"),
    "aspect": ("degrees clockwise from north; -1 = flat", "Aspect"),
    "hillshade": ("0-255 illumination", "Hillshade"),
    "tri": ("m", "Terrain Ruggedness Index (Riley 1999)"),
    "local_relief": ("m", "Local elevation difference (max − min in window)"),
    "tpi": ("m", "Topographic Position Index"),
    "valley": ("1 = valley indicator", "Valley indicator (TPI ≤ −t and gentle slope)"),
    "depression_depth": ("m", "Depression depth (filled − original)"),
    "depression": ("1 = depression ≥ minimum depth", "Depression indicator"),
    "contours": ("m", "Contour lines"),
}
FOCAL = ("elevation", "slope_deg", "slope_pct", "aspect", "hillshade", "tri", "local_relief",
         "tpi", "valley")


def dem_limitations(v: DatasetVersion, res: float, radius_cells: int) -> list[str]:
    meta = v.metadata_ or {}
    out = [
        f"Horizontal resolution {res:g} m: features narrower than about {3 * res:g} m "
        "(gullies, bunds, embankments) are not resolved and short steep slopes are smoothed.",
        f"Vertical datum: {meta.get('vertical_datum') or 'not recorded for this DEM'}.",
        ("Vertical accuracy: " + (f"±{meta['vertical_accuracy_m']} m as stated by the source."
                                  if meta.get("vertical_accuracy_m") else
                                  "not stated; treat elevation differences of a few metres "
                                  "as uncertain.")),
        "Cells on the raster edge have no slope, aspect, hillshade or ruggedness values.",
        f"Local relief / TPI use a {2 * radius_cells + 1}×{2 * radius_cells + 1} cell window "
        f"({(2 * radius_cells + 1) * res:g} m); results depend on this scale.",
        f"Contours from a {res:g} m DEM are for planning only; structure design needs a "
        "field topographic survey.",
    ]
    lineage_src = " ".join(str(x) for x in (v.lineage or {}).get("source_urls", []))
    if meta.get("source_adapter") == "copernicus_dem" or "copernicus" in lineage_src.lower():
        out.append("Copernicus GLO-30 is a surface model: buildings and tree canopy raise "
                   "elevations above the ground.")
    if v.dataset.is_demo:
        out.append("DEMONSTRATION DATA: this DEM is synthetic; outputs do not describe real "
                   "terrain.")
    return out


@handler("terrain")
def run(ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    wanted = p.get("products") or list(PRODUCTS)
    unknown = sorted(set(wanted) - set(PRODUCTS))
    if unknown:
        raise ValidationAppError(f"Unknown products: {unknown}", details={"known": list(PRODUCTS)})

    with ctx.session() as db:
        project = db.get(Project, ctx.project_id)
        v = input_version(db, project, p["dem_version_id"], kinds=("dem",),
                          formats=("geotiff",))
        dem = ctx.store.resolve(v.storage_uri)
        is_demo = v.dataset.is_demo
        with rasterio.open(dem) as src:
            if src.crs is None or not src.crs.is_projected:
                raise ValidationAppError("DEM must be in a projected CRS; run preprocessing "
                                         "to the project CRS first")
            res = abs(src.res[0])
            epsg = src.crs.to_epsg()
            footprint = box(*transform_bounds(src.crs, "EPSG:4326", *src.bounds,
                                              densify_pts=21))
            cells = src.width * src.height
        radius = max(1, round(p.get("radius_m", 5 * res) / res))
        limitations = dem_limitations(v, res, radius)
        dem_ref = version_ref(v)

    outs = {name: ctx.work_dir / f"{name}.tif" for name in FOCAL if name in wanted}
    stats: dict[str, Any] = {}
    if outs:
        stats.update(terrain.focal_pass(
            dem, outs, radius=radius, params=p,
            progress=lambda f: ctx.progress(0.05 + 0.6 * f, "neighbourhood products")))
    if {"depression", "depression_depth"} & set(wanted):
        ctx.progress(0.7, "depression filling", "priority-flood depression filling")
        outs["depression_depth"] = ctx.work_dir / "depression_depth.tif"
        outs["depression"] = ctx.work_dir / "depression.tif"
        stats.update(terrain.depressions(
            dem, outs["depression_depth"], outs["depression"],
            min_depth_m=p.get("depression_min_depth_m", 0.5),
            max_cells=ctx.settings.max_hydrology_cells))
    if "contours" in wanted:
        ctx.progress(0.85, "contours")
        outs["contours"] = ctx.work_dir / "contours.geojson"
        stats["contours"] = terrain.contours(dem, outs["contours"],
                                             interval=p.get("contour_interval_m"))
    if cells > 4_000_000 and "contours" in wanted and stats["contours"]["decimation"] > 1:
        ctx.warn(f"Contours were generated on a grid decimated by "
                 f"{stats['contours']['decimation']}× to bound memory")

    ctx.progress(0.92, "registering products")
    produced = []
    with ctx.session() as db:
        for name, path in outs.items():
            if name not in wanted:
                continue
            fmt = "geojson" if name == "contours" else "geotiff"
            obj = ctx.store.put_file(path, f"{name}.{'geojson' if fmt == 'geojson' else 'tif'}",
                                     10 * 1024**3, area="processed")
            tp = TerrainProduct(
                project_id=ctx.project_id, product_type=name, raster_uri=ctx.store.uri(obj),
                checksum_sha256=obj.sha256, file_format=fmt, crs_epsg=epsg, resolution_m=res,
                units=PRODUCTS[name][0], stats=stats.get(name, {}), footprint=from_shape(
                    footprint, srid=4326),
                job_id=ctx.job_id, dataset_version_id=dem_ref["dataset_version_id"],
                origin="model", is_demo=is_demo, created_by_id=ctx.user_id,
                parameters={"radius_cells": radius, **{k: v for k, v in p.items()
                                                       if k != "products"}},
                limitations=limitations, notes=PRODUCTS[name][1])
            db.add(tp)
            db.flush()
            produced.append({"id": str(tp.id), "product_type": name, "stats": tp.stats})
        db.commit()
    return {"dem": dem_ref, "resolution_m": res, "crs_epsg": epsg, "products": produced,
            "limitations": limitations}
