"""M05 preprocessing job: one dataset version in, one processed version out."""

from typing import Any

import geopandas as gpd
from rasterio.crs import CRS

from app.core.exceptions import ValidationAppError
from app.ingest.formats import DataKind
from app.models.geo import DatasetVersion
from app.models.project import Project
from app.processing import raster_ops, vector_ops
from app.processing.jobs import JobContext, handler
from app.processing.quality import score_version
from app.services.aoi import resolve_aoi
from app.services.datasets import version_out
from app.services.processing_io import (
    derived_dataset,
    gdal_path,
    input_version,
    register_output,
    version_ref,
)

# Units each kind is normalised to.
TARGET_UNITS = {DataKind.DEM: "m", DataKind.RAINFALL: "mm", DataKind.GROUNDWATER: "m"}
CATEGORICAL_KINDS = {DataKind.LAND_USE_LAND_COVER, DataKind.SOIL}


def _target_crs(project: Project, spec: str | None) -> CRS:
    if spec in (None, "project"):
        return CRS.from_epsg(project.metric_crs_epsg)
    try:
        crs = CRS.from_user_input(spec)
    except Exception as exc:
        raise ValidationAppError(f"Unknown CRS '{spec}'") from exc
    return crs


@handler("preprocess")
def run(ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    with ctx.session() as db:
        project = db.get(Project, ctx.project_id)
        v = input_version(db, project, p["dataset_version_id"])
        ds = v.dataset
        kind = DataKind(ds.kind)
        src = gdal_path(ctx.store, v)
        src_file = ctx.store.resolve(v.storage_uri)
        stored_mapping = dict((v.metadata_ or {}).get("mapping") or {})
        aoi, aoi_meta = resolve_aoi(db, project, p.get("aoi"))
        dst_crs = _target_crs(project, p.get("target_crs"))
        align = None
        if p.get("align_to_version_id"):
            ref = input_version(db, project, p["align_to_version_id"],
                                formats=("geotiff",))
            align = raster_ops.grid_of(ctx.store.resolve(ref.storage_uri))
        src_units, fmt = v.units, v.file_format
        source_meta = {"version": version_ref(v), "slug": ds.slug, "name": ds.name}
        provided = {"acquired_at": v.acquired_at, "confidence": v.confidence,
                    "positional_accuracy_m": v.positional_accuracy_m}

    to_unit = p.get("to_unit") or TARGET_UNITS.get(kind)
    from_unit = p.get("from_unit") or src_units
    report: dict[str, Any] = {"aoi": aoi_meta, "target_crs": dst_crs.to_string()}
    aoi_coverage = None
    ctx.progress(0.05, "preparing", f"{fmt} {kind.value} → {dst_crs.to_string()}")

    if fmt in ("geotiff", "netcdf"):
        categorical = p.get("categorical", kind in CATEGORICAL_KINDS)
        scale = 1.0
        if to_unit and not categorical:
            if from_unit is None:
                ctx.warn(f"Source units unknown; values kept as-is and labelled {to_unit}")
            else:
                scale = raster_ops.unit_factor(from_unit.split("/")[0], to_unit)
        scale = float(p.get("scale", scale))
        out = ctx.work_dir / f"{ds.slug}_processed.tif"
        result = raster_ops.warp(
            src, out, dst_crs=dst_crs, res=p.get("resolution_m"), aoi_4326=aoi,
            resampling=p.get("resampling", "nearest" if categorical else "bilinear"),
            categorical=categorical, src_nodata=p.get("src_nodata"), scale=scale,
            align_to=align, progress=lambda f: ctx.progress(0.1 + 0.6 * f, "warping"))
        if p.get("fill_nodata_max_px"):
            ctx.progress(0.72, "filling small NoData gaps")
            filled = raster_ops.fill_small_gaps(out, int(p["fill_nodata_max_px"]))
            report["nodata_cells_filled"] = filled
            ctx.warn(f"{filled} NoData cells were interpolated (gaps ≤ "
                     f"{p['fill_nodata_max_px']} cells); see metadata")
        ctx.progress(0.8, "statistics and missing-data detection")
        stats = raster_ops.band_stats(out)
        regions, frac = raster_ops.nodata_regions(out, aoi)
        aoi_coverage = round(1 - frac, 4)
        report.update({"grid": result.grid.as_dict(), "resampling": p.get("resampling"),
                       "unit_scale": scale, "units": to_unit or from_unit,
                       "nodata": result.nodata, "statistics": stats,
                       "missing_data": {"aoi_nodata_fraction": round(frac, 4),
                                        "nodata_regions": regions}})
        if frac > 0.05:
            ctx.warn(f"{frac:.1%} of the area of interest has no data")
        out_name = out.name
    elif fmt in ("geojson", "kml", "shp_zip"):
        gdf = gpd.read_file(src, engine="pyogrio")
        ctx.progress(0.3, "cleaning vector data")
        gdf, vrep = vector_ops.process_vector(
            gdf, aoi_4326=aoi, repair=p.get("repair", True), dedupe=p.get("dedupe", True),
            explode=p.get("explode", False))
        if len(gdf) == 0:
            raise ValidationAppError("No features remain after preprocessing", details=vrep)
        out = ctx.work_dir / f"{ds.slug}_processed.geojson"
        gdf.to_file(out, driver="GeoJSON", engine="pyogrio")
        report["vector"] = vrep
        report["missing_data"] = {"null_attributes": vrep["null_attributes"]}
        out_name = out.name
    elif fmt == "csv":
        if kind not in (DataKind.RAINFALL, DataKind.GROUNDWATER):
            raise ValidationAppError("CSV preprocessing supports rainfall and groundwater")
        mapping = {**stored_mapping, **(p.get("csv_mapping") or {})}
        out = ctx.work_dir / f"{ds.slug}_processed.csv"
        trep = vector_ops.process_table(
            src_file, out,
            mapping=mapping, kind=kind.value, aoi_4326=aoi,
            from_unit=(from_unit or to_unit), to_unit=to_unit,
            dedupe=p.get("dedupe", True), station_col=p.get("station_column"))
        report["table"] = trep
        report["missing_data"] = {"series": trep["series"]}
        incomplete = [s for s, g in trep["series"].items()
                      if g.get("completeness_pct", 100) < 90]
        if incomplete:
            ctx.warn(f"{len(incomplete)} series are less than 90% complete: "
                     f"{', '.join(incomplete[:5])}")
        out_name = out.name
    else:
        raise ValidationAppError(f"Unsupported format {fmt}")

    ctx.progress(0.9, "registering processed dataset")
    lineage = {"job_id": str(ctx.job_id), "inputs": [source_meta["version"]],
               "operations": {k: v for k, v in p.items() if k != "dataset_version_id"}}
    with ctx.session() as db:
        project = db.get(Project, ctx.project_id)
        src_ds = db.get(DatasetVersion, source_meta["version"]["dataset_version_id"]).dataset
        out_ds = derived_dataset(db, project, slug=f"{src_ds.slug}-processed",
                                 name=f"{src_ds.name} (processed)", kind=kind.value,
                                 level="processed", source=src_ds, user_id=ctx.user_id)
        version, created = register_output(
            db, ctx.store, out_ds, out, out_name, method="preprocess", user_id=ctx.user_id,
            provided={**provided, "units": to_unit or from_unit}, lineage=lineage,
            metadata={"preprocessing": report}, flags=[f"warning:{w}"[:200]
                                                      for w in ctx.warnings])
        quality = score_version(version_out(version), kind.value, aoi_coverage)
        version.metadata_ = {**version.metadata_, "quality": quality}
        db.commit()
        return {"dataset_id": str(out_ds.id), "dataset_version_id": str(version.id),
                "version": version.version, "created": created,
                "checksum_sha256": version.checksum_sha256, "quality": quality,
                "missing_data": report.get("missing_data")}
