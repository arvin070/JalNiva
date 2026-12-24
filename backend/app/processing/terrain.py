"""M06 terrain analysis.

Algorithms (all on a DEM in a projected, metre-based CRS):
- Slope / aspect: Horn (1981) 3×3 finite differences; aspect in degrees clockwise from
  north, -1 for flat cells. Slope in degrees and percent.
- Hillshade: standard illumination model (azimuth 315°, altitude 45° by default).
- Terrain Ruggedness Index: Riley et al. (1999), square root of summed squared
  differences to the 8 neighbours (metres).
- Local relief: max − min elevation in a (2r+1)² window (metres).
- Topographic Position Index: elevation − mean of the surrounding window (metres);
  valley indicator where TPI ≤ −threshold and slope ≤ max slope (after Weiss 2001).
- Depressions: depth of priority-flood filling (PySheds); cells deeper than a minimum.
- Contours: marching squares (contourpy) on cell centres.

Rasters are processed block by block with a halo, so memory stays bounded. Depression
filling and contours need the whole grid and are refused above configured limits.
"""

import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

import contourpy
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.windows import Window
from scipy import ndimage
from shapely.geometry import LineString, mapping

from app.core.exceptions import ValidationAppError
from app.processing.raster_ops import BLOCK, FLOAT_NODATA, windows

SLOPE_CLASSES_PCT = (0, 3, 8, 15, 30, 50)  # class edges in percent; last class is ≥ 50
ASPECT_SECTORS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _neighbours(z: np.ndarray):
    return (z[:-2, :-2], z[:-2, 1:-1], z[:-2, 2:], z[1:-1, :-2], z[1:-1, 1:-1],
            z[1:-1, 2:], z[2:, :-2], z[2:, 1:-1], z[2:, 2:])


def horn_gradients(z: np.ndarray, dx: float, dy: float) -> tuple[np.ndarray, np.ndarray]:
    """dz/dx (east) and dz/dy (south, rows increase downward) for the interior of z."""
    a, b, c, d, _, f, g, h, i = _neighbours(z)
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8 * dx)
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8 * dy)
    return dzdx, dzdy


def slope_aspect(z: np.ndarray, dx: float, dy: float):
    dzdx, dzdy = horn_gradients(z, dx, dy)
    rise = np.hypot(dzdx, dzdy)
    slope_deg = np.degrees(np.arctan(rise))
    slope_pct = 100 * rise
    a = np.degrees(np.arctan2(dzdy, -dzdx))
    aspect = np.where(a < 0, 90 - a, np.where(a > 90, 360 - a + 90, 90 - a))
    aspect = np.where(rise == 0, -1.0, aspect % 360)
    return slope_deg, slope_pct, aspect, dzdx, dzdy


def hillshade(dzdx: np.ndarray, dzdy: np.ndarray, azimuth: float = 315.0,
              altitude: float = 45.0) -> np.ndarray:
    zenith = math.radians(90 - altitude)
    az = math.radians((360 - azimuth + 90) % 360)
    slope = np.arctan(np.hypot(dzdx, dzdy))
    aspect = np.arctan2(dzdy, -dzdx)
    aspect = np.where(aspect < 0, aspect + 2 * math.pi, aspect)
    hs = 255 * (math.cos(zenith) * np.cos(slope)
                + math.sin(zenith) * np.sin(slope) * np.cos(az - aspect))
    return np.clip(hs, 0, 255)


def tri(z: np.ndarray) -> np.ndarray:
    n = _neighbours(z)
    centre = n[4]
    return np.sqrt(sum((x - centre) ** 2 for k, x in enumerate(n) if k != 4))


def _nan_filter(z: np.ndarray, radius: int, kind: str) -> np.ndarray:
    size = 2 * radius + 1
    if kind == "max":
        out = ndimage.maximum_filter(np.where(np.isnan(z), -np.inf, z), size=size,
                                     mode="constant", cval=-np.inf)
    elif kind == "min":
        out = ndimage.minimum_filter(np.where(np.isnan(z), np.inf, z), size=size,
                                     mode="constant", cval=np.inf)
    else:  # mean of the window excluding the centre cell
        valid = ~np.isnan(z)
        s = ndimage.uniform_filter(np.where(valid, z, 0.0), size=size, mode="constant") * size**2
        c = ndimage.uniform_filter(valid.astype(float), size=size, mode="constant") * size**2
        s, c = s - np.where(valid, z, 0.0), c - valid
        with np.errstate(invalid="ignore", divide="ignore"):
            out = s / c
        out = np.where(c > 0, out, np.nan)
    return np.where(np.isfinite(out), out, np.nan)


def local_relief(z: np.ndarray, radius: int) -> np.ndarray:
    return _nan_filter(z, radius, "max") - _nan_filter(z, radius, "min")


def tpi(z: np.ndarray, radius: int) -> np.ndarray:
    return z - _nan_filter(z, radius, "mean")


class Accumulator:
    """Running statistics for a product, merged block by block."""

    def __init__(self) -> None:
        self.n, self.s, self.s2 = 0, 0.0, 0.0
        self.lo, self.hi = math.inf, -math.inf
        self.hist: dict[str, int] = {}

    def add(self, a: np.ndarray) -> None:
        v = a[np.isfinite(a)]
        if v.size:
            self.n += v.size
            self.s += float(v.sum())
            self.s2 += float((v.astype("float64") ** 2).sum())
            self.lo, self.hi = min(self.lo, float(v.min())), max(self.hi, float(v.max()))

    def count(self, labels: np.ndarray, names: tuple[str, ...]) -> None:
        for k, name in enumerate(names):
            self.hist[name] = self.hist.get(name, 0) + int((labels == k).sum())

    def result(self) -> dict[str, Any]:
        if not self.n:
            return {"valid_cells": 0}
        mean = self.s / self.n
        out: dict[str, Any] = {"min": round(self.lo, 4), "max": round(self.hi, 4),
                               "mean": round(mean, 4),
                               "std": round(math.sqrt(max(0.0, self.s2 / self.n - mean**2)), 4),
                               "valid_cells": self.n}
        if self.hist:
            total = sum(self.hist.values()) or 1
            out["distribution_pct"] = {k: round(100 * v / total, 2) for k, v in self.hist.items()}
        return out


def slope_class_labels() -> tuple[str, ...]:
    e = SLOPE_CLASSES_PCT
    return tuple(f"{e[i]}-{e[i + 1]}%" for i in range(len(e) - 1)) + (f">={e[-1]}%",)


def focal_pass(dem: Path, outputs: dict[str, Path], *, radius: int, params: dict[str, Any],
               progress: Callable[[float], None]) -> dict[str, dict[str, Any]]:
    """One windowed pass producing every neighbourhood product."""
    halo = max(1, radius) + 1
    stats = {name: Accumulator() for name in outputs}
    with rasterio.open(dem) as src:
        if src.crs is None or not src.crs.is_projected:
            raise ValidationAppError("Terrain analysis needs a DEM in a projected (metre) CRS; "
                                     "preprocess it to the project CRS first")
        dx, dy = abs(src.res[0]), abs(src.res[1])
        nod = src.nodata
        profile = src.profile | {"dtype": "float32", "nodata": FLOAT_NODATA, "count": 1,
                                 "compress": "deflate", "tiled": True,
                                 "blockxsize": BLOCK, "blockysize": BLOCK}
        dsts = {k: rasterio.open(p, "w", **profile) for k, p in outputs.items()}
        try:
            blocks = list(windows(src.width, src.height))
            for idx, win in enumerate(blocks):
                big = Window(win.col_off - halo, win.row_off - halo,
                             win.width + 2 * halo, win.height + 2 * halo)
                z = src.read(1, window=big, boundless=True, fill_value=nod).astype("float64")
                if nod is not None:
                    z[z == nod] = np.nan
                inner = (slice(halo, halo + win.height), slice(halo, halo + win.width))
                # 3×3 products are computed on the halo-1 ring, then cropped.
                core = z[halo - 1: halo + win.height + 1, halo - 1: halo + win.width + 1]
                sdeg, spct, asp, dzdx, dzdy = slope_aspect(core, dx, dy)
                prod = {
                    "elevation": z[inner],
                    "slope_deg": sdeg, "slope_pct": spct, "aspect": asp,
                    "hillshade": hillshade(dzdx, dzdy, params.get("azimuth", 315.0),
                                           params.get("altitude", 45.0)),
                    "tri": tri(core),
                }
                if {"local_relief", "tpi", "valley"} & set(outputs):
                    prod["local_relief"] = local_relief(z, radius)[inner]
                    t = tpi(z, radius)[inner]
                    prod["tpi"] = t
                    valley = (t <= -params.get("valley_tpi_m", 1.0)) & (
                        sdeg <= params.get("valley_max_slope_deg", 10.0))
                    prod["valley"] = np.where(np.isnan(t), np.nan, valley.astype("float64"))
                for name, dst in dsts.items():
                    arr = prod[name]
                    arr = np.where(np.isnan(z[inner]), np.nan, arr)
                    stats[name].add(arr)
                    if name == "slope_pct":
                        lab = np.digitize(arr, SLOPE_CLASSES_PCT[1:])
                        stats[name].count(np.where(np.isnan(arr), -1, lab), slope_class_labels())
                    if name == "aspect":
                        sec = np.where(arr < 0, -1, ((arr + 22.5) // 45) % 8)
                        stats[name].count(np.where(np.isnan(arr), -2, sec), ASPECT_SECTORS)
                        stats[name].hist["flat"] = stats[name].hist.get("flat", 0) + int(
                            (sec == -1).sum())
                    dst.write(np.where(np.isfinite(arr), arr, FLOAT_NODATA).astype("float32"),
                              1, window=win)
                progress((idx + 1) / len(blocks))
        finally:
            for dst in dsts.values():
                dst.close()
    return {k: a.result() for k, a in stats.items()}


def depressions(dem: Path, out_depth: Path, out_flag: Path, *, min_depth_m: float,
                max_cells: int) -> dict[str, Any]:
    """Depression depth = filled DEM − DEM (priority-flood via PySheds)."""
    from pysheds.grid import Grid

    with rasterio.open(dem) as src:
        if src.width * src.height > max_cells:
            raise ValidationAppError("DEM too large for in-memory depression filling")
        profile = src.profile | {"dtype": "float32", "nodata": FLOAT_NODATA,
                                 "compress": "deflate", "tiled": True,
                                 "blockxsize": BLOCK, "blockysize": BLOCK}
        z = src.read(1).astype("float64")
        nod = src.nodata
    grid = Grid.from_raster(str(dem))
    r = grid.read_raster(str(dem))
    filled = np.asarray(grid.fill_depressions(grid.fill_pits(r)), dtype="float64")
    depth = filled - z
    if nod is not None:
        depth[z == nod] = np.nan
    depth = np.where(depth < 1e-6, 0.0, depth)
    flag = np.where(np.isnan(depth), np.nan, (depth >= min_depth_m).astype("float64"))
    for path, arr in ((out_depth, depth), (out_flag, flag)):
        with rasterio.open(path, "w", **profile) as dst:
            dst.write(np.where(np.isfinite(arr), arr, FLOAT_NODATA).astype("float32"), 1)
    acc_d, acc_f = Accumulator(), Accumulator()
    acc_d.add(np.where(depth > 0, depth, np.nan))
    acc_f.add(flag)
    cell_area = abs(profile["transform"].a * profile["transform"].e)
    return {"depression_depth": {**acc_d.result(),
                                 "cells_filled": int(np.nansum(depth > 0)),
                                 "volume_m3": round(float(np.nansum(depth)) * cell_area, 1)},
            "depression": {**acc_f.result(),
                           "flagged_cells": int(np.nansum(flag == 1)),
                           "flagged_area_m2": round(float(np.nansum(flag == 1)) * cell_area, 1)}}


def nice_interval(relief: float) -> float:
    raw = max(relief / 20, 0.5)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def contours(dem: Path, out: Path, *, interval: float | None, max_cells: int = 25_000_000
             ) -> dict[str, Any]:
    with rasterio.open(dem) as src:
        step = max(1, math.ceil(math.sqrt(src.width * src.height / max_cells)))
        z = src.read(1, out_shape=(src.height // step, src.width // step)).astype("float64")
        if src.nodata is not None:
            z[z == src.nodata] = np.nan
        tr, crs = src.transform, src.crs
        rx, ry = tr.a * src.width / z.shape[1], tr.e * src.height / z.shape[0]
    finite = z[np.isfinite(z)]
    if finite.size == 0:
        raise ValidationAppError("DEM has no valid cells")
    lo, hi = float(finite.min()), float(finite.max())
    interval = interval or nice_interval(hi - lo)
    xs = tr.c + (np.arange(z.shape[1]) + 0.5) * rx
    ys = tr.f + (np.arange(z.shape[0]) + 0.5) * ry
    gen = contourpy.contour_generator(xs, ys, np.ma.masked_invalid(z), line_type="Separate")
    to4326 = Transformer.from_crs(crs, 4326, always_xy=True)
    features, level = [], math.ceil(lo / interval) * interval
    tolerance = abs(rx) / 2
    while level <= hi:
        for seg in gen.lines(level):
            if len(seg) < 2:
                continue
            line = LineString(seg).simplify(tolerance)
            if line.length == 0:
                continue
            lon, lat = to4326.transform(*np.asarray(line.coords).T)
            features.append({"type": "Feature",
                             "geometry": mapping(LineString(zip(lon, lat, strict=True))),
                             "properties": {"elevation_m": round(level, 3),
                                            "major": abs(level / (5 * interval)
                                                         - round(level / (5 * interval))) < 1e-9}})
        level += interval
    out.write_text(json.dumps({"type": "FeatureCollection", "features": features,
                               "properties": {"interval_m": interval, "decimation": step}}))
    return {"interval_m": interval, "features": len(features), "decimation": step,
            "min_level": math.ceil(lo / interval) * interval}


def sample(dem: Path, lon: float, lat: float) -> dict[str, Any]:
    """Nearest-cell and bilinear elevation at a WGS84 point."""
    with rasterio.open(dem) as src:
        x, y = Transformer.from_crs(4326, src.crs, always_xy=True).transform(lon, lat)
        col_f, row_f = ~src.transform * (x, y)
        if not (0 <= col_f < src.width and 0 <= row_f < src.height):
            return {"inside": False}
        r, c = int(row_f), int(col_f)
        nearest = float(src.read(1, window=Window(c, r, 1, 1))[0, 0])
        if src.nodata is not None and nearest == src.nodata:
            return {"inside": True, "nodata": True}
        # Bilinear between the four surrounding cell centres.
        fx, fy = col_f - 0.5, row_f - 0.5
        c0, r0 = math.floor(fx), math.floor(fy)
        win = src.read(1, window=Window(c0, r0, 2, 2), boundless=True,
                       fill_value=src.nodata if src.nodata is not None else np.nan)
        bil = None
        if win.shape == (2, 2) and (src.nodata is None or not (win == src.nodata).any()):
            tx, ty = fx - c0, fy - r0
            bil = float(win[0, 0] * (1 - tx) * (1 - ty) + win[0, 1] * tx * (1 - ty)
                        + win[1, 0] * (1 - tx) * ty + win[1, 1] * tx * ty)
        return {"inside": True, "nodata": False, "nearest_m": round(nearest, 3),
                "bilinear_m": round(bil, 3) if bil is not None else None,
                "cell": {"row": r, "col": c}, "cell_size_m": abs(src.res[0]),
                "crs": src.crs.to_string()}
