"""Screening geometries for a candidate: assumed footprint, potential inundation, access.

All three are planning approximations for overlap checks, not designs:
- footprint: a circle of an assumed radius per structure type (configurable);
- inundation: DEM cells connected to the site whose elevation is at or below the site
  elevation plus an assumed water height, within a search radius (impounding types only);
- access route: a caller-supplied line, buffered by an assumed corridor width.
"""

from typing import Any

import numpy as np
from pyproj import Transformer
from rasterio.features import shapes
from rasterio.windows import Window
from rasterio.windows import transform as win_tr
from scipy import ndimage
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, shape
from shapely.ops import transform as shp_transform
from shapely.ops import unary_union

FOOTPRINT_RADIUS_M = {"check_dam": 15.0, "percolation_tank": 40.0, "farm_pond": 25.0,
                      "recharge_structure": 5.0, "recharge_pit": 3.0, "recharge_trench": 10.0,
                      "contour_bund": 20.0}
IMPOUNDING = {"check_dam": 2.0, "percolation_tank": 3.0}  # assumed water height (m)
ACCESS_WIDTH_M = 6.0
MAX_INUNDATION_RADIUS_M = 1500.0


def to_ll(crs):
    t = Transformer.from_crs(crs, 4326, always_xy=True)
    return lambda g: shp_transform(lambda x, y, z=None: t.transform(x, y), g)


def to_m(crs):
    t = Transformer.from_crs(4326, crs, always_xy=True)
    return lambda g: shp_transform(lambda x, y, z=None: t.transform(x, y), g)


def footprint(structure_type: str, x: float, y: float, radii: dict[str, float] | None = None
              ) -> Polygon:
    r = (radii or {}).get(structure_type, FOOTPRINT_RADIUS_M.get(structure_type, 10.0))
    return Point(x, y).buffer(r, 32)


def inundation(dem, x: float, y: float, height_m: float, upstream: np.ndarray | None,
               max_radius_m: float = MAX_INUNDATION_RADIUS_M) -> tuple[MultiPolygon | None,
                                                                       dict[str, Any]]:
    """`dem` is a candidates_job.Grid; `upstream` marks cells draining to the site (from
    the flow model) so water is only ponded behind the structure, never downstream.
    Returns (polygon in DEM CRS, stats)."""
    if upstream is None:
        return None, {"assessed": False, "reason": "needs a flow model (flow_job_id) to keep "
                                                   "ponding upstream of the site"}
    rc = dem.rc(x, y)
    if rc is None or not np.isfinite(dem.a[rc]):
        return None, {"assessed": False, "reason": "site outside DEM or on NoData"}
    r, c = rc
    k = int(max_radius_m // dem.res)
    r0, c0 = max(0, r - k), max(0, c - k)
    win = dem.a[r0: r + k + 1, c0: c + k + 1]
    crest = float(dem.a[r, c]) + height_m
    up = upstream[r0: r + k + 1, c0: c + k + 1]
    mask = np.isfinite(win) & (win <= crest) & up
    lab, _ = ndimage.label(mask, structure=np.ones((3, 3)))
    comp = lab == lab[r - r0, c - c0]
    touches_edge = bool(comp[0, :].any() or comp[-1, :].any() or comp[:, 0].any()
                        or comp[:, -1].any())
    tr = win_tr(Window(c0, r0, win.shape[1], win.shape[0]), dem.tr)
    polys = [shape(g) for g, v in shapes(comp.astype("uint8"), mask=comp, transform=tr) if v]
    geom = unary_union(polys)
    geom = MultiPolygon([geom]) if isinstance(geom, Polygon) else geom
    depth = np.where(comp, crest - win, 0)
    cell = dem.res * dem.res
    return geom, {"assessed": True, "assumed_water_height_m": height_m,
                  "crest_elevation_m": round(crest, 2), "area_m2": round(float(comp.sum()) *
                                                                          cell, 1),
                  "volume_m3": round(float(depth.sum()) * cell, 1),
                  "reached_search_limit": touches_edge,
                  "method": "connected DEM cells ≤ site elevation + assumed height"}


def access(route_4326: dict | None, crs, width_m: float = ACCESS_WIDTH_M):
    if not route_4326:
        return None
    line = to_m(crs)(shape(route_4326))
    if not isinstance(line, LineString):
        return None
    return line, line.buffer(width_m / 2, cap_style="flat")
