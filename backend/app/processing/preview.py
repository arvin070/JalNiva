"""Quick-look PNG rendering of raster products, warped to EPSG:4326 for web map overlay.

Previews are for viewing only; analysis always uses the GeoTIFF.
"""

import io
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from rasterio.warp import calculate_default_transform

RAMPS = {
    "terrain": [(0.0, (40, 110, 60)), (0.35, (170, 190, 100)), (0.65, (190, 150, 90)),
                (1.0, (245, 245, 245))],
    "slope": [(0.0, (255, 255, 204)), (0.5, (253, 141, 60)), (1.0, (189, 0, 38))],
    "gray": [(0.0, (0, 0, 0)), (1.0, (255, 255, 255))],
    "diverging": [(0.0, (33, 102, 172)), (0.5, (247, 247, 247)), (1.0, (178, 24, 43))],
    "sequential": [(0.0, (247, 251, 255)), (0.5, (107, 174, 214)), (1.0, (8, 48, 107))],
    "aspect": [(0.0, (230, 25, 75)), (0.25, (255, 225, 25)), (0.5, (60, 180, 75)),
               (0.75, (0, 130, 200)), (1.0, (230, 25, 75))],
}

PRODUCT_RAMP = {"elevation": "terrain", "slope_deg": "slope", "slope_pct": "slope",
                "aspect": "aspect", "hillshade": "gray", "tri": "slope",
                "local_relief": "slope", "tpi": "diverging"}
BINARY = {"valley", "depression", "stream_mask"}


def _ramp(values: np.ndarray, ramp: str) -> np.ndarray:
    stops = RAMPS[ramp]
    pos = [s for s, _ in stops]
    return np.stack([np.interp(values, pos, [c[i] for _, c in stops]) for i in range(3)],
                    axis=-1)


def render_png(path: Path, product_type: str, max_size: int = 1024
               ) -> tuple[bytes, list[list[float]]]:
    """Returns PNG bytes and the image corners [[W,N],[E,N],[E,S],[W,S]] in lon/lat."""
    with rasterio.open(path) as src:
        tr, w, h = calculate_default_transform(src.crs, "EPSG:4326", src.width, src.height,
                                               *src.bounds)
        scale = max(w / max_size, h / max_size, 1)
        w, h = max(1, int(w / scale)), max(1, int(h / scale))
        tr = tr * tr.scale(scale, scale)
        resampling = Resampling.nearest if product_type in BINARY else Resampling.bilinear
        with WarpedVRT(src, crs="EPSG:4326", transform=tr, width=w, height=h,
                       resampling=resampling) as vrt:
            data = vrt.read(1, masked=True)
    valid = ~np.ma.getmaskarray(data) & np.isfinite(data.filled(np.nan))
    rgba = np.zeros((h, w, 4), dtype="uint8")
    vals = data.filled(np.nan).astype("float64")
    if product_type in BINARY:
        on = valid & (vals >= 0.5)
        rgba[on] = (33, 113, 181, 200)
    elif valid.any():
        if product_type == "aspect":
            norm = np.where(vals < 0, np.nan, vals / 360)
        else:
            lo, hi = np.percentile(vals[valid], [2, 98])
            if product_type == "tpi":
                m = max(abs(lo), abs(hi)) or 1.0
                lo, hi = -m, m
            norm = (vals - lo) / ((hi - lo) or 1.0)
        rgb = _ramp(np.clip(np.nan_to_num(norm, nan=0.0), 0, 1),
                    PRODUCT_RAMP.get(product_type, "sequential"))
        rgba[..., :3] = rgb.astype("uint8")
        rgba[..., 3] = np.where(valid & np.isfinite(norm), 255, 0)
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, "PNG", optimize=True)
    west, north = tr.c, tr.f
    east, south = west + w * tr.a, north + h * tr.e
    return buf.getvalue(), [[west, north], [east, north], [east, south], [west, south]]
