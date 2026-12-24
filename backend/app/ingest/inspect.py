"""Read-only inspection of uploaded/downloaded files.

Each inspector opens the file with GDAL (via rasterio / pyogrio) or the csv module and
returns facts only: CRS, extent (reprojected to EPSG:4326), resolution, counts, units,
time range and quality flags. Nothing is guessed silently; every assumption becomes a
quality flag.
"""

import csv
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyogrio
import rasterio
from pyproj import CRS, Transformer
from rasterio.warp import transform_bounds
from shapely.geometry import box

from app.core.exceptions import ValidationAppError
from app.ingest.formats import DataKind, FileFormat

MAX_STATS_PIXELS = 1024  # rasters are decimated to at most 1024x1024 for statistics
POINT_PAD_DEG = 1e-5  # ~1.1 m


@dataclass
class Inspection:
    file_format: FileFormat
    source_crs: str | None = None
    bounds_4326: tuple[float, float, float, float] | None = None
    resolution_m: float | None = None
    feature_count: int | None = None
    units: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    completeness_pct: float | None = None
    quality_flags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def footprint(self):
        """Extent polygon. A point/line extent with zero width or height is padded by
        POINT_PAD_DEG (~1 m) so it stays a valid polygon; see finalise()."""
        if not self.bounds_4326:
            return None
        minx, miny, maxx, maxy = self.bounds_4326
        if maxx - minx < POINT_PAD_DEG or maxy - miny < POINT_PAD_DEG:
            minx, maxx = minx - POINT_PAD_DEG, maxx + POINT_PAD_DEG
            miny, maxy = miny - POINT_PAD_DEG, maxy + POINT_PAD_DEG
        return box(minx, miny, maxx, maxy)

    def finalise(self) -> "Inspection":
        if self.bounds_4326:
            minx, miny, maxx, maxy = self.bounds_4326
            self.metadata["bounds_4326"] = list(self.bounds_4326)
            if maxx - minx < POINT_PAD_DEG or maxy - miny < POINT_PAD_DEG:
                self.quality_flags.append("footprint_padded_degenerate_extent")
        return self


def _crs_label(crs) -> str | None:
    if crs is None:
        return None
    epsg = crs.to_epsg()
    return f"EPSG:{epsg}" if epsg else crs.to_wkt()[:300]


def _check_bounds(b, flags: list[str]) -> tuple[float, float, float, float] | None:
    minx, miny, maxx, maxy = b
    if not (-180 <= minx <= maxx <= 180 and -90 <= miny <= maxy <= 90):
        flags.append("extent_out_of_range")
        return None
    return (round(minx, 7), round(miny, 7), round(maxx, 7), round(maxy, 7))


# ---- rasters ----------------------------------------------------------------------------


def _pixel_size_m(ds) -> float | None:
    if ds.crs is None:
        return None
    rx, ry = abs(ds.res[0]), abs(ds.res[1])
    if ds.crs.is_projected:
        unit = CRS.from_user_input(ds.crs.to_wkt()).axis_info[0].unit_name
        return round(max(rx, ry), 3) if unit in ("metre", "meter") else None
    # Geographic: measure one pixel at the raster centre in its local UTM zone.
    cx = (ds.bounds.left + ds.bounds.right) / 2
    cy = (ds.bounds.bottom + ds.bounds.top) / 2
    zone = int((cx + 180) // 6) + 1
    t = Transformer.from_crs(ds.crs.to_wkt(), 32600 + zone if cy >= 0 else 32700 + zone,
                             always_xy=True)
    x0, y0 = t.transform(cx, cy)
    x1, _ = t.transform(cx + rx, cy)
    _, y2 = t.transform(cx, cy + ry)
    return round(max(abs(x1 - x0), abs(y2 - y0)), 3)


def _raster_stats(ds, band: int = 1) -> tuple[dict[str, Any], float | None]:
    scale = max(ds.width / MAX_STATS_PIXELS, ds.height / MAX_STATS_PIXELS, 1)
    shape = (max(1, int(ds.height / scale)), max(1, int(ds.width / scale)))
    data = ds.read(band, out_shape=shape, masked=True)
    valid = data.compressed()
    completeness = round(100 * valid.size / data.size, 2) if data.size else None
    if valid.size == 0:
        return {"valid_pixels": 0}, completeness
    stats = {
        "min": float(np.min(valid)), "max": float(np.max(valid)),
        "mean": round(float(np.mean(valid)), 4), "std": round(float(np.std(valid)), 4),
        "sampled_shape": list(shape), "decimated": scale > 1,
    }
    return stats, completeness


def inspect_raster(path: str, fmt: FileFormat, kind: DataKind,
                   variable: str | None = None) -> Inspection:
    info = Inspection(file_format=fmt)
    try:
        with rasterio.open(path) as top:
            subdatasets = list(top.subdatasets)
            target = path
            if subdatasets:
                info.metadata["variables"] = [s.split(":")[-1] for s in subdatasets]
                pick = next((s for s in subdatasets if variable and s.endswith(f":{variable}")),
                            None)
                if variable and pick is None:
                    raise ValidationAppError(f"Variable '{variable}' not found",
                                             details={"variables": info.metadata["variables"]})
                target = pick or subdatasets[0]
                info.metadata["variable"] = target.split(":")[-1]
        with rasterio.open(target) as ds:
            info.metadata.update({
                "driver": ds.driver, "width": ds.width, "height": ds.height,
                "band_count": ds.count, "dtype": ds.dtypes[0], "nodata": ds.nodata,
                "transform": list(ds.transform)[:6],
            })
            info.source_crs = _crs_label(ds.crs)
            b = ds.bounds
            if ds.crs is not None:
                info.bounds_4326 = _check_bounds(
                    transform_bounds(ds.crs, "EPSG:4326", *b, densify_pts=21), info.quality_flags)
            elif -180 <= b.left <= b.right <= 180 and -90 <= b.bottom <= b.top <= 90:
                # NetCDF grids often omit a CRS. Treat as lon/lat only with an explicit flag.
                info.source_crs = "EPSG:4326 (assumed)"
                info.bounds_4326 = _check_bounds(
                    (b.left, min(b.bottom, b.top), b.right, max(b.bottom, b.top)),
                    info.quality_flags)
                info.quality_flags.append("crs_missing_assumed_wgs84")
            else:
                info.quality_flags.append("crs_missing")
            info.resolution_m = _pixel_size_m(ds)
            if ds.nodata is None:
                info.quality_flags.append("nodata_undefined")
            stats, info.completeness_pct = _raster_stats(ds)
            info.metadata["band1_stats"] = stats
            tags = ds.tags()
            band_tags = ds.tags(1)
            var = band_tags.get("NETCDF_VARNAME")
            # Units of the data variable only; never of coordinate variables (lat#units...).
            info.units = (ds.units[0] if ds.units and ds.units[0] else None) \
                or band_tags.get("units") or (tags.get(f"{var}#units") if var else None)
            times = next((v for k, v in tags.items() if k.startswith("NETCDF_DIM_time_VALUES")),
                         None)
            if times:
                info.metadata["time_values"] = times[:500]
            info.feature_count = ds.count
    except rasterio.errors.RasterioIOError as exc:
        raise ValidationAppError(f"Cannot read raster: {exc}") from exc

    if kind == DataKind.DEM and info.metadata.get("band_count", 1) != 1:
        info.quality_flags.append("dem_has_multiple_bands")
    if kind == DataKind.DEM and "band1_stats" in info.metadata:
        s = info.metadata["band1_stats"]
        # Earth's surface spans about -430 m (Dead Sea) to 8849 m (Everest).
        if s.get("min", 0) < -500 or s.get("max", 0) > 9000:
            info.quality_flags.append("dem_values_outside_plausible_range")
    return info


# ---- vectors ----------------------------------------------------------------------------


def _vector_path(path: str, fmt: FileFormat, info: Inspection) -> str:
    if fmt != FileFormat.SHP_ZIP:
        return path
    try:
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if not n.startswith("__MACOSX")]
            bad = [n for n in names if n.startswith("/") or ".." in Path(n).parts]
            if bad:
                raise ValidationAppError("ZIP contains unsafe paths")
    except zipfile.BadZipFile as exc:
        raise ValidationAppError("Not a valid ZIP archive") from exc
    shps = [n for n in names if n.lower().endswith(".shp")]
    if len(shps) != 1:
        raise ValidationAppError(f"ZIP must contain exactly one .shp file (found {len(shps)})")
    stem = shps[0][:-4]
    present = {n[len(stem):].lower() for n in names if n.startswith(stem)}
    missing = [ext for ext in (".shx", ".dbf") if ext not in present]
    if missing:
        raise ValidationAppError(f"Shapefile is missing {', '.join(missing)}")
    if ".prj" not in present:
        info.quality_flags.append("shapefile_prj_missing")
    info.metadata["shapefile"] = shps[0]
    return f"/vsizip/{path}/{shps[0]}"


def inspect_vector(path: str, fmt: FileFormat, kind: DataKind) -> Inspection:
    info = Inspection(file_format=fmt)
    src = _vector_path(path, fmt, info)
    try:
        meta = pyogrio.read_info(src, force_feature_count=True, force_total_bounds=True)
    except Exception as exc:
        raise ValidationAppError(f"Cannot read vector data: {exc}") from exc
    info.feature_count = int(meta["features"])
    crs = meta.get("crs")
    info.metadata.update({
        "driver": meta.get("driver"), "geometry_type": meta.get("geometry_type"),
        "fields": [{"name": n, "type": t} for n, t in zip(meta["fields"], meta["dtypes"],
                                                          strict=False)],
        "layer_name": meta.get("layer_name"),
    })
    if crs is None:
        if fmt in (FileFormat.GEOJSON, FileFormat.KML):
            crs = "EPSG:4326"  # both formats are defined in WGS 84
        else:
            info.quality_flags.append("crs_missing")
    info.source_crs = crs
    bounds = meta.get("total_bounds")
    if crs and bounds is not None and not np.any(np.isnan(bounds)):
        info.bounds_4326 = _check_bounds(
            transform_bounds(crs, "EPSG:4326", *bounds, densify_pts=21), info.quality_flags)
    if info.feature_count == 0:
        info.quality_flags.append("no_features")

    gtype = (meta.get("geometry_type") or "").lower()
    expect = {DataKind.DRAINAGE: "line", DataKind.ADMINISTRATIVE_BOUNDARY: "polygon",
              DataKind.CADASTRAL: "polygon"}.get(kind)
    if expect and expect not in gtype and gtype != "unknown":
        info.quality_flags.append(f"unexpected_geometry_type_for_{kind.value}")
    return info


# ---- CSV observations -------------------------------------------------------------------

LON_NAMES = ("lon", "long", "longitude", "x")
LAT_NAMES = ("lat", "latitude", "y")
DATE_NAMES = ("date", "datetime", "time", "observation_date", "obs_date")
VALUE_HINTS = {
    DataKind.RAINFALL: ("rainfall_mm", "rainfall", "precip_mm", "precipitation", "rain_mm"),
    DataKind.GROUNDWATER: ("depth_mbgl", "water_level_mbgl", "water_level", "depth_to_water",
                           "wl_mbgl"),
    DataKind.INFILTRATION: ("rate_mm_h", "infiltration_mm_h", "infiltration_rate",
                            "final_infiltration_rate"),
}


def _find(columns: list[str], names, explicit: str | None) -> str | None:
    if explicit:
        if explicit not in columns:
            raise ValidationAppError(f"Column '{explicit}' not found", details={"columns": columns})
        return explicit
    lower = {c.lower().strip(): c for c in columns}
    return next((lower[n] for n in names if n in lower), None)


def _parse_date(value: str) -> date | None:
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def inspect_csv(path: str, kind: DataKind, mapping: dict[str, str] | None = None) -> Inspection:
    mapping = mapping or {}
    info = Inspection(file_format=FileFormat.CSV)
    with open(path, encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(65536)
        fh.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(fh, dialect=dialect)
        columns = list(reader.fieldnames or [])
        if not columns:
            raise ValidationAppError("CSV has no header row")
        lon_c = _find(columns, LON_NAMES, mapping.get("lon"))
        lat_c = _find(columns, LAT_NAMES, mapping.get("lat"))
        date_c = _find(columns, DATE_NAMES, mapping.get("date"))
        value_c = _find(columns, VALUE_HINTS.get(kind, ()), mapping.get("value"))

        rows = bad_coords = bad_dates = bad_values = 0
        xs, ys, dates = [], [], []
        for row in reader:
            rows += 1
            if lon_c and lat_c:
                try:
                    x, y = float(row[lon_c]), float(row[lat_c])
                    if -180 <= x <= 180 and -90 <= y <= 90:
                        xs.append(x)
                        ys.append(y)
                    else:
                        bad_coords += 1
                except (TypeError, ValueError):
                    bad_coords += 1
            if date_c:
                d = _parse_date(row.get(date_c) or "")
                if d:
                    dates.append(d)
                else:
                    bad_dates += 1
            if value_c:
                try:
                    float(row[value_c])
                except (TypeError, ValueError):
                    bad_values += 1

    if rows == 0:
        raise ValidationAppError("CSV has no data rows")
    if kind in VALUE_HINTS and value_c is None:
        raise ValidationAppError(
            f"No measurement column found for {kind.value}; pass mapping value=<column>",
            details={"columns": columns, "expected_any_of": list(VALUE_HINTS[kind])})
    if kind in (DataKind.RAINFALL, DataKind.GROUNDWATER) and date_c is None:
        raise ValidationAppError("No date column found; pass mapping date=<column>",
                                 details={"columns": columns})

    info.feature_count = rows
    info.metadata.update({"columns": columns, "delimiter": dialect.delimiter,
                          "mapping": {"lon": lon_c, "lat": lat_c, "date": date_c,
                                      "value": value_c},
                          "invalid": {"coordinates": bad_coords, "dates": bad_dates,
                                      "values": bad_values}})
    if xs:
        info.source_crs = "EPSG:4326"
        info.bounds_4326 = (min(xs), min(ys), max(xs), max(ys))
        info.metadata["distinct_locations"] = len(set(zip(xs, ys, strict=True)))
    elif lon_c is None:
        info.quality_flags.append("no_coordinates")
    if dates:
        info.period_start, info.period_end = min(dates), max(dates)
    checks = [c for c in (bad_dates if date_c else None, bad_values if value_c else None)
              if c is not None]
    worst = max(checks, default=0)
    info.completeness_pct = round(100 * (rows - worst) / rows, 2)
    for name, count in (("coordinates", bad_coords), ("dates", bad_dates), ("values", bad_values)):
        if count:
            info.quality_flags.append(f"invalid_{name}:{count}")
    return info


def inspect_file(path: Path, fmt: FileFormat, kind: DataKind,
                 options: dict[str, Any] | None = None) -> Inspection:
    options = options or {}
    if fmt in (FileFormat.GEOTIFF, FileFormat.NETCDF):
        info = inspect_raster(str(path), fmt, kind, options.get("variable"))
    elif fmt == FileFormat.CSV:
        info = inspect_csv(str(path), kind, options.get("csv_mapping"))
    else:
        info = inspect_vector(str(path), fmt, kind)
    return info.finalise()

