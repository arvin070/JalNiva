"""Window-by-window raster preprocessing (never loads a whole raster).

CRS transformation, AOI clipping, grid alignment, resampling, NoData handling and unit
scaling happen in one pass through a GDAL WarpedVRT, one output block at a time.
"""

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.features import geometry_mask, shapes
from rasterio.fill import fillnodata
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds, transform_geom
from rasterio.windows import Window
from shapely.geometry import mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from app.core.exceptions import ValidationAppError

BLOCK = 512
FLOAT_NODATA = -9999.0
FILL_MAX_CELLS = 25_000_000  # fillnodata needs the whole band in memory

RESAMPLING = {
    "nearest": Resampling.nearest, "bilinear": Resampling.bilinear,
    "cubic": Resampling.cubic, "average": Resampling.average, "mode": Resampling.mode,
    "min": Resampling.min, "max": Resampling.max,
}

# Linear unit factors to metres; depth units for rainfall share them.
LENGTH_UNITS = {"m": 1.0, "metre": 1.0, "meter": 1.0, "metres": 1.0, "meters": 1.0,
                "cm": 0.01, "mm": 0.001, "km": 1000.0, "ft": 0.3048, "feet": 0.3048,
                "foot": 0.3048, "us_ft": 1200 / 3937, "in": 0.0254, "inch": 0.0254}


def unit_factor(from_unit: str | None, to_unit: str | None) -> float:
    """Multiplicative factor between two length/depth units. Unknown units are an error."""
    if not from_unit or not to_unit or from_unit.strip().lower() == to_unit.strip().lower():
        return 1.0
    # "m below ground level" → "m", "mm/day" → "mm": the leading token is the length unit.
    a = from_unit.strip().lower().split()[0].split("/")[0]
    b = to_unit.strip().lower().split()[0].split("/")[0]
    if a == b:
        return 1.0
    if a not in LENGTH_UNITS or b not in LENGTH_UNITS:
        raise ValidationAppError(
            f"Cannot convert '{from_unit}' to '{to_unit}'; give an explicit scale factor",
            details={"known_units": sorted(LENGTH_UNITS)})
    return LENGTH_UNITS[a] / LENGTH_UNITS[b]


@dataclass
class Grid:
    crs: CRS
    transform: Affine
    width: int
    height: int

    @property
    def res(self) -> tuple[float, float]:
        return abs(self.transform.a), abs(self.transform.e)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        minx, maxy = self.transform.c, self.transform.f
        return minx, maxy - self.height * self.res[1], minx + self.width * self.res[0], maxy

    def as_dict(self) -> dict:
        return {"crs": self.crs.to_string(), "transform": list(self.transform)[:6],
                "width": self.width, "height": self.height, "resolution": list(self.res)}


def aligned_grid(bounds: tuple[float, float, float, float], crs: CRS, res: float,
                 origin: tuple[float, float] = (0.0, 0.0)) -> Grid:
    """Smallest grid of `res` cells covering `bounds`, snapped to a reference origin so
    rasters processed separately line up cell for cell."""
    if res <= 0:
        raise ValidationAppError("resolution must be positive")
    ox, oy = origin
    minx = ox + math.floor((bounds[0] - ox) / res) * res
    maxx = ox + math.ceil((bounds[2] - ox) / res) * res
    miny = oy + math.floor((bounds[1] - oy) / res) * res
    maxy = oy + math.ceil((bounds[3] - oy) / res) * res
    width, height = round((maxx - minx) / res), round((maxy - miny) / res)
    if width < 1 or height < 1:
        raise ValidationAppError("The area of interest is smaller than one cell")
    if width * height > 400_000_000:
        raise ValidationAppError("Target grid exceeds 400 million cells; use a coarser "
                                 "resolution or a smaller area of interest")
    return Grid(crs, Affine(res, 0, minx, 0, -res, maxy), width, height)


def grid_of(path: Path) -> Grid:
    with rasterio.open(path) as ds:
        return Grid(ds.crs, ds.transform, ds.width, ds.height)


def windows(width: int, height: int, block: int = BLOCK) -> Iterator[Window]:
    for row in range(0, height, block):
        for col in range(0, width, block):
            yield Window(col, row, min(block, width - col), min(block, height - row))


def aoi_in_crs(aoi_4326: BaseGeometry, crs: CRS) -> BaseGeometry:
    return shape(transform_geom("EPSG:4326", crs, mapping(aoi_4326)))


@dataclass
class WarpResult:
    grid: Grid
    nodata: float | int
    dtype: str
    valid_cells: int
    total_cells: int
    aoi_cells: int
    filled_cells: int = 0


def warp(src_path: Path, dst_path: Path, *, dst_crs: CRS, res: float | None,
         aoi_4326: BaseGeometry | None, resampling: str = "bilinear",
         categorical: bool = False, src_nodata: float | None = None,
         dst_nodata: float | None = None, scale: float = 1.0,
         align_to: Grid | None = None, band: int = 1,
         progress: Callable[[float], None] | None = None) -> WarpResult:
    """Reproject + clip + resample + align + NoData + unit scaling, block by block."""
    if resampling not in RESAMPLING:
        raise ValidationAppError(f"Unknown resampling '{resampling}'",
                                 details={"options": sorted(RESAMPLING)})
    if categorical and resampling not in ("nearest", "mode"):
        raise ValidationAppError("Categorical rasters must use nearest or mode resampling")

    with rasterio.open(src_path) as src:
        if src.crs is None:
            raise ValidationAppError("Source raster has no CRS; cannot transform it")
        nodata_in = src_nodata if src_nodata is not None else src.nodata
        if align_to is not None:
            target_res, origin = align_to.res[0], (align_to.transform.c, align_to.transform.f)
            dst_crs = align_to.crs
        else:
            native = abs(src.res[0]) if src.crs.is_projected else None
            target_res = res or native
            if target_res is None:
                raise ValidationAppError("resolution_m is required when the source is in "
                                         "geographic coordinates")
            origin = (0.0, 0.0)
        if aoi_4326 is not None:
            aoi_dst = aoi_in_crs(aoi_4326, dst_crs)
            src_bounds_dst = transform_bounds(src.crs, dst_crs, *src.bounds, densify_pts=21)
            ab = aoi_dst.bounds
            bounds = (max(ab[0], src_bounds_dst[0]), max(ab[1], src_bounds_dst[1]),
                      min(ab[2], src_bounds_dst[2]), min(ab[3], src_bounds_dst[3]))
            if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                raise ValidationAppError("The raster does not overlap the area of interest")
        else:
            aoi_dst = None
            bounds = transform_bounds(src.crs, dst_crs, *src.bounds, densify_pts=21)
        grid = aligned_grid(bounds, dst_crs, target_res, origin)

        if categorical:
            dtype = src.dtypes[band - 1]
            out_nodata = dst_nodata if dst_nodata is not None else (
                nodata_in if nodata_in is not None else 0)
        else:
            dtype = "float32"
            out_nodata = dst_nodata if dst_nodata is not None else FLOAT_NODATA

        profile = {"driver": "GTiff", "width": grid.width, "height": grid.height, "count": 1,
                   "dtype": dtype, "crs": dst_crs, "transform": grid.transform,
                   "nodata": out_nodata, "tiled": True, "blockxsize": BLOCK,
                   "blockysize": BLOCK, "compress": "deflate", "BIGTIFF": "IF_SAFER"}
        valid = total = in_aoi = 0
        with WarpedVRT(src, crs=dst_crs, transform=grid.transform, width=grid.width,
                       height=grid.height, resampling=RESAMPLING[resampling],
                       src_nodata=nodata_in, nodata=out_nodata, dtype=dtype) as vrt, \
                rasterio.open(dst_path, "w", **profile) as dst:
            blocks = list(windows(grid.width, grid.height))
            for i, win in enumerate(blocks):
                data = vrt.read(band, window=win)
                nod = data == out_nodata
                if not categorical:
                    # Source NoData is mapped to out_nodata by the VRT; NaN/inf are too.
                    nod |= ~np.isfinite(data)
                    data = np.where(nod, out_nodata, data * scale).astype(dtype)
                if aoi_dst is not None:
                    win_tr = rasterio.windows.transform(win, grid.transform)
                    outside = geometry_mask([mapping(aoi_dst)], out_shape=data.shape,
                                            transform=win_tr)
                    data = np.where(outside, out_nodata, data).astype(dtype)
                    nod |= outside
                    in_aoi += int((~outside).sum())
                else:
                    in_aoi += data.size
                valid += int((~nod).sum())
                total += data.size
                dst.write(data, 1, window=win)
                if progress and i % 8 == 0:
                    progress((i + 1) / len(blocks))
            dst.update_tags(PROCESSING="jalniva.preprocess")
    return WarpResult(grid, out_nodata, dtype, valid, total, in_aoi)


def fill_small_gaps(path: Path, max_distance_px: int) -> int:
    """Interpolate NoData holes up to `max_distance_px` cells wide (GDAL FillNodata).
    Needs the band in memory, so it is skipped above FILL_MAX_CELLS."""
    with rasterio.open(path, "r+") as ds:
        if ds.width * ds.height > FILL_MAX_CELLS:
            raise ValidationAppError("Raster too large for gap filling in memory")
        data = ds.read(1)
        mask = data != ds.nodata
        before = int((~mask).sum())
        filled = fillnodata(data, mask=mask.astype("uint8"), max_search_distance=max_distance_px)
        ds.write(filled.astype(ds.dtypes[0]), 1)
        after = int((filled == ds.nodata).sum())
    return before - after


def nodata_regions(path: Path, aoi_4326: BaseGeometry | None, max_dim: int = 512,
                   min_cells: int = 4) -> tuple[list[dict], float]:
    """Vectorise NoData areas inside the AOI on a decimated grid.
    Returns (GeoJSON polygons in EPSG:4326, nodata fraction inside the AOI)."""
    with rasterio.open(path) as ds:
        scale = max(ds.width / max_dim, ds.height / max_dim, 1)
        shp = (max(1, int(ds.height / scale)), max(1, int(ds.width / scale)))
        data = ds.read(1, out_shape=shp, resampling=Resampling.nearest)
        tr = ds.transform * Affine.scale(ds.width / shp[1], ds.height / shp[0])
        nod = (data == ds.nodata) | ~np.isfinite(data.astype("float64"))
        inside = np.ones(shp, bool)
        if aoi_4326 is not None:
            inside = ~geometry_mask([mapping(aoi_in_crs(aoi_4326, ds.crs))], out_shape=shp,
                                    transform=tr)
        hole = nod & inside
        frac = float(hole.sum() / max(1, inside.sum()))
        polys = [shape(g) for g, v in shapes(hole.astype("uint8"), mask=hole, transform=tr)
                 if v == 1]
        polys = [p for p in polys if p.area >= min_cells * abs(tr.a * tr.e)]
        crs = ds.crs
    if not polys:
        return [], frac
    merged = unary_union(polys)
    return [transform_geom(crs, "EPSG:4326", mapping(merged))], frac


def band_stats(path: Path) -> dict:
    """Exact statistics, computed block by block."""
    n = 0
    s = s2 = 0.0
    lo, hi = math.inf, -math.inf
    with rasterio.open(path) as ds:
        for win in windows(ds.width, ds.height):
            data = ds.read(1, window=win, masked=True).compressed().astype("float64")
            data = data[np.isfinite(data)]
            if data.size:
                n += data.size
                s += float(data.sum())
                s2 += float((data * data).sum())
                lo, hi = min(lo, float(data.min())), max(hi, float(data.max()))
        total = ds.width * ds.height
    if n == 0:
        return {"valid_cells": 0, "total_cells": total}
    mean = s / n
    return {"min": lo, "max": hi, "mean": round(mean, 4),
            "std": round(math.sqrt(max(0.0, s2 / n - mean * mean)), 4),
            "valid_cells": n, "total_cells": total,
            "completeness_pct": round(100 * n / total, 2)}
