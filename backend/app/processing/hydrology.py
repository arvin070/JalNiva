"""M07 hydrology core: DEM conditioning, D8 flow, outlets, incremental basin labelling.

Conditioning and flow routing use PySheds (fill pits → fill depressions → resolve flats
→ D8 flow direction → flow accumulation). Basin labelling, outlet topology and tracing
are numba-compiled loops over the flow-direction grid, O(cells).

D8 encoding (PySheds default): N=64, NE=128, E=1, SE=2, S=4, SW=8, W=16, NW=32.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numba
import numpy as np
import rasterio
from affine import Affine
from pyproj import Transformer
from scipy import ndimage

from app.core.exceptions import ValidationAppError
from app.processing.raster_ops import BLOCK

DIRMAP = (64, 128, 1, 2, 4, 8, 16, 32)
OFFSETS = {64: (-1, 0), 128: (-1, 1), 1: (0, 1), 2: (1, 1), 4: (1, 0), 8: (1, -1),
           16: (0, -1), 32: (-1, -1)}
FDIR_NODATA = 0


@dataclass
class FlowModel:
    dem: np.ndarray          # original elevations (nan = nodata)
    conditioned: np.ndarray  # depression-free surface
    fdir: np.ndarray         # D8 codes, 0 = no flow / nodata
    acc: np.ndarray          # upstream cells including the cell itself
    transform: Affine
    crs: Any
    valid: np.ndarray        # bool mask of DEM data

    @property
    def cell_area_m2(self) -> float:
        return abs(self.transform.a * self.transform.e)

    @property
    def shape(self) -> tuple[int, int]:
        return self.dem.shape


def build_flow_model(dem_path: Path, max_cells: int) -> tuple[FlowModel, dict[str, Any]]:
    from pysheds.grid import Grid

    with rasterio.open(dem_path) as src:
        if src.crs is None or not src.crs.is_projected:
            raise ValidationAppError("Hydrology needs a DEM in a projected (metre) CRS")
        if src.width * src.height > max_cells:
            raise ValidationAppError(
                f"DEM has {src.width * src.height:,} cells; the in-memory limit is "
                f"{max_cells:,}. Clip to a smaller area or coarsen the resolution.")
        dem = src.read(1).astype("float64")
        nod = src.nodata
        transform, crs = src.transform, src.crs
    valid = np.isfinite(dem) if nod is None else (dem != nod) & np.isfinite(dem)
    dem[~valid] = np.nan

    # NoData connected to the raster edge is "exterior" (sea or outside the study area):
    # give it a low elevation for routing so adjacent cells drain into it, as a coast
    # drains to the sea. PySheds would otherwise route flow along the NoData edge.
    # Interior NoData (voids) stays NoData and is reported.
    lab, nlab = ndimage.label(~valid)
    border = np.unique(np.concatenate([lab[0, :], lab[-1, :], lab[:, 0], lab[:, -1]]))
    exterior = np.isin(lab, border[border > 0])
    voids = ~valid & ~exterior
    routed = np.where(valid, dem, np.nan)
    if exterior.any():
        routed[exterior] = np.nanmin(dem) - 100.0
    routed[voids] = -9999.0
    routing_path = dem_path.with_name(f"{dem_path.stem}.routing.tif")
    with rasterio.open(dem_path) as src:
        prof = src.profile | {"dtype": "float64", "nodata": -9999.0}
    with rasterio.open(routing_path, "w", **prof) as dst:
        dst.write(routed, 1)

    grid = Grid.from_raster(str(routing_path))
    raster = grid.read_raster(str(routing_path))
    pits = grid.fill_pits(raster)
    filled = grid.fill_depressions(pits)
    flats = grid.resolve_flats(filled)
    fdir_r = grid.flowdir(flats, dirmap=DIRMAP)
    acc = np.asarray(grid.accumulation(fdir_r, dirmap=DIRMAP), dtype="float64")
    fdir = np.asarray(fdir_r, dtype="int32")
    fdir[~valid] = FDIR_NODATA
    fdir[~np.isin(fdir, DIRMAP)] = FDIR_NODATA  # pysheds marks pits/flats with -1/-2
    acc[~valid] = 0
    conditioned = np.asarray(flats, dtype="float64")
    conditioned[~valid] = np.nan

    routing_path.unlink(missing_ok=True)
    raised = np.where(valid, np.asarray(filled, dtype="float64") - dem, 0)
    stats = {
        "cells": int(valid.sum()), "nodata_cells": int((~valid).sum()),
        "exterior_nodata_cells": int(exterior.sum()), "interior_void_cells": int(voids.sum()),
        "cells_raised_by_filling": int((raised > 1e-6).sum()),
        "max_fill_depth_m": round(float(np.nanmax(raised)) if raised.size else 0.0, 3),
        "fill_volume_m3": round(float(np.nansum(raised)) * abs(transform.a * transform.e), 1),
        "flat_cells_resolved": int(((np.asarray(flats) - np.asarray(filled)) > 0).sum()),
        "no_flow_cells": int(((fdir == FDIR_NODATA) & valid).sum()),
        "steps": ["exterior NoData treated as outlet (sea / outside)", "fill_pits",
                  "fill_depressions (priority-flood)", "resolve_flats",
                  "D8 flow direction", "flow accumulation"],
    }
    stats["conditioning_fraction"] = round(stats["cells_raised_by_filling"] /
                                           max(1, stats["cells"]), 4)
    return FlowModel(dem, conditioned, fdir, acc, transform, crs, valid), stats


def write_flow_products(model: FlowModel, folder: Path) -> dict[str, Path]:
    base = {"driver": "GTiff", "height": model.shape[0], "width": model.shape[1], "count": 1,
            "crs": model.crs, "transform": model.transform, "compress": "deflate",
            "tiled": True, "blockxsize": BLOCK, "blockysize": BLOCK}
    out = {}
    for name, arr, dtype, nod in (
        ("conditioned_dem", model.conditioned, "float32", -9999.0),
        ("flow_direction", model.fdir, "int16", FDIR_NODATA),
        ("flow_accumulation", np.where(model.valid, model.acc, -1), "float32", -1.0),
    ):
        path = folder / f"{name}.tif"
        with rasterio.open(path, "w", dtype=dtype, nodata=nod, **base) as dst:
            dst.write(np.where(np.isfinite(arr), arr, nod).astype(dtype), 1)
            if name == "flow_direction":
                dst.update_tags(D8_ENCODING="N=64,NE=128,E=1,SE=2,S=4,SW=8,W=16,NW=32")
        out[name] = path
    return out


def load_flow(fdir_path: Path, acc_path: Path, dem_path: Path) -> FlowModel:
    with rasterio.open(fdir_path) as f, rasterio.open(acc_path) as a, \
            rasterio.open(dem_path) as d:
        fdir = f.read(1).astype("int32")
        acc = a.read(1).astype("float64")
        dem = d.read(1).astype("float64")
        nod = d.nodata
        transform, crs = f.transform, f.crs
        if dem.shape != fdir.shape:
            raise ValidationAppError("DEM and flow rasters are not on the same grid")
    valid = acc >= 0
    if nod is not None:
        dem[dem == nod] = np.nan
    acc[~valid] = 0
    return FlowModel(dem, dem.copy(), fdir, acc, transform, crs, valid)


# ---- numba kernels --------------------------------------------------------------------


@numba.njit(cache=True)
def _downstream(fdir: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Flat index of the D8 receiver of each cell; -1 if the cell has no direction or
    its receiver is off-grid / NoData (the cell is then a terminal outlet)."""
    rows, cols = fdir.shape
    down = np.full(rows * cols, -1, dtype=np.int64)
    for r in range(rows):
        for c in range(cols):
            d = fdir[r, c]
            if d == 64:
                rr, cc = r - 1, c
            elif d == 128:
                rr, cc = r - 1, c + 1
            elif d == 1:
                rr, cc = r, c + 1
            elif d == 2:
                rr, cc = r + 1, c + 1
            elif d == 4:
                rr, cc = r + 1, c
            elif d == 8:
                rr, cc = r + 1, c - 1
            elif d == 16:
                rr, cc = r, c - 1
            elif d == 32:
                rr, cc = r - 1, c - 1
            else:
                continue
            if 0 <= rr < rows and 0 <= cc < cols and valid[rr, cc]:
                down[r * cols + c] = rr * cols + cc
    return down


@numba.njit(cache=True)
def _label(order: np.ndarray, down: np.ndarray, seeds: np.ndarray) -> np.ndarray:
    """Propagate outlet labels upstream. `order` lists cells from most to least
    accumulation, so each cell's receiver is labelled before the cell itself."""
    lab = seeds.copy()
    for k in range(order.size):
        i = order[k]
        if lab[i] == 0:
            d = down[i]
            if d >= 0:
                lab[i] = lab[d]
    return lab


def downstream_index(model: "FlowModel") -> np.ndarray:
    return _downstream(model.fdir.astype(np.int32), model.valid)


def label_basins(model: FlowModel, outlets: list[int], down: np.ndarray) -> np.ndarray:
    """Incremental basin labels (1..n in the order of `outlets`, 0 = unassigned)."""
    seeds = np.zeros(model.fdir.size, dtype=np.int64)
    for k, idx in enumerate(outlets, start=1):
        seeds[idx] = k
    order = np.argsort(-model.acc.ravel(), kind="stable").astype(np.int64)
    return _label(order, down, seeds).reshape(model.shape)


# ---- outlets ----------------------------------------------------------------------------


def to_cell(model: FlowModel, lon: float, lat: float) -> tuple[int, int] | None:
    x, y = Transformer.from_crs(4326, model.crs, always_xy=True).transform(lon, lat)
    col, row = ~model.transform * (x, y)
    r, c = int(np.floor(row)), int(np.floor(col))
    if 0 <= r < model.shape[0] and 0 <= c < model.shape[1] and model.valid[r, c]:
        return r, c
    return None


def cell_lonlat(model: FlowModel, r: int, c: int) -> tuple[float, float]:
    x, y = model.transform * (c + 0.5, r + 0.5)
    return Transformer.from_crs(model.crs, 4326, always_xy=True).transform(x, y)


def snap(model: FlowModel, r: int, c: int, max_distance_m: float,
         min_acc_cells: float) -> tuple[int, int, float, bool]:
    """Move an outlet to the highest-accumulation cell within max_distance_m that also
    meets min_acc_cells (standard pour-point snapping). Returns (row, col, distance_m,
    snapped)."""
    res = abs(model.transform.a)
    k = int(max_distance_m // res)
    r0, r1 = max(0, r - k), min(model.shape[0], r + k + 1)
    c0, c1 = max(0, c - k), min(model.shape[1], c + k + 1)
    win = model.acc[r0:r1, c0:c1]
    rr, cc = np.indices(win.shape)
    dist = np.hypot((rr + r0 - r) * res, (cc + c0 - c) * res)
    cand = (dist <= max_distance_m) & (win >= min_acc_cells)
    if not cand.any():
        return r, c, 0.0, False
    best = np.where(cand, win, -1)
    flat = int(np.argmax(best))
    br, bc = divmod(flat, win.shape[1])
    return br + r0, bc + c0, float(dist[br, bc]), True


def terminal_outlets(model: FlowModel, down: np.ndarray, min_acc_cells: float,
                     limit: int) -> list[int]:
    """Cells whose flow leaves the DEM (edge, NoData or sea) with enough upstream area."""
    flat_acc = model.acc.ravel()
    valid = model.valid.ravel()
    term = np.flatnonzero(valid & (down < 0) & (flat_acc >= min_acc_cells))
    term = term[np.argsort(-flat_acc[term], kind="stable")]
    return [int(i) for i in term[:limit]]


def junction_outlets(model: FlowModel, down: np.ndarray, min_acc_cells: float,
                     limit: int) -> list[int]:
    """Stream cells (acc ≥ threshold) that drain directly into a confluence: each one is
    the outlet of a sub-watershed between junctions."""
    flat_acc = model.acc.ravel()
    stream = flat_acc >= min_acc_cells
    src = np.flatnonzero(stream & (down >= 0))
    tgt = down[src]
    tgt_ok = stream[tgt]
    src, tgt = src[tgt_ok], tgt[tgt_ok]
    indeg = np.bincount(tgt, minlength=flat_acc.size)
    outs = src[indeg[tgt] >= 2]
    outs = outs[np.argsort(-flat_acc[outs], kind="stable")]
    return [int(i) for i in outs[:limit]]


def trace_downstream(down: np.ndarray, start: int, max_steps: int = 10_000_000) -> list[int]:
    path, i, n = [start], start, 0
    while down[i] >= 0 and n < max_steps:
        i = int(down[i])
        path.append(i)
        n += 1
    return path
