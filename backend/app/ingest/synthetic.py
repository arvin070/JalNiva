"""SYNTHETIC fixtures for tests and demonstrations. NOT real data.

Every artefact is generated mathematically, named with a `synthetic_` prefix and tagged
`SYNTHETIC=true` / `data_nature=synthetic` inside the file. Coordinates fall near
Nagercoil only so they land inside the study-area envelope; the shapes, values and
names do not describe real terrain, rivers, wells, rainfall or land parcels.
"""

import csv
import json
import shutil
import tempfile
import zipfile
from datetime import date, timedelta
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
import rasterio
from rasterio.shutil import copy as rio_copy
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, Polygon

LABEL = "SYNTHETIC - generated test data, not real observations"
ORIGIN = (77.40, 8.20)  # top-left corner, degrees


def dem_geotiff(path: Path, size: int = 64) -> Path:
    """A smooth synthetic hill (metres), EPSG:4326, ~30 m pixels, nodata = -9999."""
    yy, xx = np.mgrid[0:size, 0:size]
    hill = 40 + 60 * np.exp(-(((xx - size / 2) ** 2 + (yy - size / 2) ** 2) / (size * 4)))
    data = hill.astype("float32")
    data[0, 0] = -9999  # one nodata pixel to exercise completeness
    with rasterio.open(path, "w", driver="GTiff", height=size, width=size, count=1,
                       dtype="float32", crs="EPSG:4326", nodata=-9999,
                       transform=from_origin(*ORIGIN, 1 / 3600, 1 / 3600)) as dst:
        dst.write(data, 1)
        dst.set_band_unit(1, "m")
        dst.update_tags(SYNTHETIC="true", DESCRIPTION=LABEL)
    return path


def valley_dem(path: Path, n: int = 120, res: float = 30.0, ridge: bool = True,
               origin: tuple[float, float] = (765000.0, 910000.0), pit: bool = True) -> Path:
    """SYNTHETIC drainage basin in UTM 43N (EPSG:32643), metres.

    A main valley runs north→south down the middle column to an outlet on the south edge;
    two tributaries join it from the north-west and north-east at mid-height. With
    `ridge`, a rim along the west, north and east edges closes the basin so the whole
    catchment lies inside the raster. `pit` adds one artificial 3 m depression.
    """
    from shapely.geometry import LineString as _Line
    from shapely.geometry import Point as _Pt

    mid = n // 2
    channels = [_Line([(mid, mid), (mid, n - 1)]),          # main stem (col, row)
                _Line([(5, 5), (mid, mid)]), _Line([(n - 6, 5), (mid, mid)])]
    z = np.zeros((n, n), dtype="float64")
    for row in range(n):
        for col in range(n):
            d = min(c.distance(_Pt(col, row)) for c in channels)
            z[row, col] = 20 + 0.30 * (n - 1 - row) + 0.25 * d
    if ridge:
        # A rim whose crest sits 3 cells inside every edge, so the divide is inside the
        # raster; a notch at the outlet lets the main valley through the south rim.
        rows, cols = np.indices((n, n))
        d = np.minimum.reduce([cols, n - 1 - cols, rows, n - 1 - rows])
        bump = np.clip(6.0 * (4 - np.abs(d - 3)), 0, None)
        notch = (rows >= n - 8) & (np.abs(cols - mid) <= 2)
        z += np.where(notch, 0.0, bump)
        # Outer ring as NoData (like sea around a coast) except at the outlet notch, so
        # border cells drain out of the raster instead of along its edge.
        z[(d == 0) & ~notch] = -9999.0
    if pit:
        z[mid + 20, mid + 25] -= 3.0  # interior cell, never on the NoData ring
    with rasterio.open(path, "w", driver="GTiff", height=n, width=n, count=1,
                       dtype="float32", crs="EPSG:32643", nodata=-9999,
                       transform=from_origin(*origin, res, res)) as dst:
        dst.write(z.astype("float32"), 1)
        dst.set_band_unit(1, "m")
        dst.update_tags(SYNTHETIC="true", DESCRIPTION=LABEL)
    return path


def rainfall_series_csv(path: Path, years: int = 12, start_year: int = 2010,
                        seed: int = 42) -> Path:
    """SYNTHETIC daily rainfall for one station: seeded random numbers shaped by an
    invented two-monsoon pattern. Not observed rainfall."""
    rng = np.random.RandomState(seed)
    # Invented chance of rain and mean wet-day depth by month (two-monsoon shape).
    wet_p = [0.10, 0.08, 0.15, 0.30, 0.40, 0.45, 0.40, 0.35, 0.40, 0.60, 0.65, 0.35]
    wet_mm = [6, 6, 8, 12, 14, 14, 12, 11, 13, 18, 20, 12]
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "station", "lon", "lat", "rainfall_mm", "data_nature"])
        d = date(start_year, 1, 1)
        while d.year < start_year + years:
            m = d.month - 1
            mm = round(rng.exponential(wet_mm[m]), 1) if rng.rand() < wet_p[m] else 0.0
            w.writerow([d.isoformat(), "SYN-STN-A", 77.41, 8.19, mm, "synthetic"])
            d += timedelta(days=1)
    return path


def lulc_raster(path: Path, n: int = 120, res: float = 30.0,
                origin: tuple[float, float] = (765000.0, 910000.0)) -> Path:
    """SYNTHETIC land-cover raster on the valley_dem grid: class 1 west half, class 2 east
    half, class 9 in a 10-cell strip on the east edge (to test unmapped classes)."""
    data = np.ones((n, n), dtype="uint8")
    data[:, n // 2:] = 2
    data[:, n - 10:] = 9
    with rasterio.open(path, "w", driver="GTiff", height=n, width=n, count=1, dtype="uint8",
                       crs="EPSG:32643", nodata=0, transform=from_origin(*origin, res, res)) as dst:
        dst.write(data, 1)
        dst.update_tags(SYNTHETIC="true", DESCRIPTION=LABEL)
    return path


def _utm_to_ll(x: float, y: float) -> tuple[float, float]:
    from pyproj import Transformer
    return Transformer.from_crs(32643, 4326, always_xy=True).transform(x, y)


def subsurface_fixtures(folder: Path, n: int = 120, res: float = 30.0,
                        origin: tuple[float, float] = (765000.0, 910000.0)) -> dict[str, Path]:
    """SYNTHETIC soil, geology, well and infiltration-test files on the valley_dem grid.
    Values are invented; a 6-cell strip in the middle has no soil polygon on purpose."""
    folder.mkdir(parents=True, exist_ok=True)
    x0, y0 = origin
    x1, y1 = x0 + n * res, y0 - n * res
    xm = x0 + (n // 2) * res

    def poly(xa, xb):
        return Polygon([_utm_to_ll(xa, y0), _utm_to_ll(xb, y0), _utm_to_ll(xb, y1),
                        _utm_to_ll(xa, y1)])

    soil = gpd.GeoDataFrame(
        {"hsg": ["B", "D"], "texture": ["sandy loam", "clay loam"], "perm_mm_h": [25.0, 2.0],
         "nature": ["synthetic", "synthetic"]},
        geometry=[poly(x0, xm - 3 * res), poly(xm + 3 * res, x1)], crs=4326)
    paths = {"soil": folder / "synthetic_soil.geojson",
             "geology": folder / "synthetic_geology.geojson",
             "wells": folder / "synthetic_wells_series.csv",
             "infiltration": folder / "synthetic_infiltration.csv"}
    soil.to_file(paths["soil"], driver="GeoJSON", engine="pyogrio")
    geo = gpd.GeoDataFrame({"rock": ["SYN-gneiss", "SYN-alluvium"]},
                           geometry=[poly(x0, xm), poly(xm, x1)], crs=4326)
    geo.to_file(paths["geology"], driver="GeoJSON", engine="pyogrio")
    with open(paths["wells"], "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["well_id", "obs_date", "longitude", "latitude", "depth_mbgl", "data_nature"])
        for k in range(8):
            cx = x0 + (15 + (k % 4) * 30) * res
            cy = y0 - (20 + (k // 4) * 60) * res
            lon, lat = _utm_to_ll(cx, cy)
            base = 4.0 + k * 1.2
            for year in range(2018, 2024):
                w.writerow([f"SYN-W{k + 1}", f"{year}-05-15", lon, lat,
                            round(base + 0.1 * (year - 2018), 2), "synthetic"])
                w.writerow([f"SYN-W{k + 1}", f"{year}-11-15", lon, lat,
                            round(base - 2.0, 2), "synthetic"])
    with open(paths["infiltration"], "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["site", "lon", "lat", "rate_mm_h", "method", "data_nature"])
        for k in range(3):
            lon, lat = _utm_to_ll(x0 + (30 + 20 * k) * res, y0 - 40 * res)
            w.writerow([f"SYN-T{k + 1}", lon, lat, [30, 12, 3][k], "double-ring", "synthetic"])
    return paths


def rainfall_netcdf(path: Path, size: int = 8) -> Path:
    """A single-band synthetic rainfall grid (mm). GDAL's netCDF driver only supports
    CreateCopy, so a temporary GeoTIFF is written first and copied."""
    data = np.linspace(0, 30, size * size, dtype="float32").reshape(size, size)
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "grid.tif"
        with rasterio.open(src, "w", driver="GTiff", height=size, width=size, count=1,
                           dtype="float32", crs="EPSG:4326", nodata=-999,
                           transform=from_origin(*ORIGIN, 0.01, 0.01)) as dst:
            dst.write(data, 1)
            dst.update_tags(1, units="mm", long_name="synthetic rainfall")
            dst.update_tags(SYNTHETIC="true", title=LABEL)
        rio_copy(src, path, driver="netCDF")
    return path


def _streams() -> gpd.GeoDataFrame:
    x, y = ORIGIN
    return gpd.GeoDataFrame(
        {"name": ["Synthetic Stream A", "Synthetic Stream B"], "order": [1, 2],
         "data_nature": ["synthetic", "synthetic"]},
        geometry=[LineString([(x, y), (x + 0.01, y - 0.01)]),
                  LineString([(x + 0.01, y - 0.01), (x + 0.02, y - 0.03)])],
        crs="EPSG:4326")


def _units() -> gpd.GeoDataFrame:
    x, y = ORIGIN
    sq = lambda dx: Polygon([(x + dx, y), (x + dx + 0.02, y), (x + dx + 0.02, y - 0.02),  # noqa: E731
                             (x + dx, y - 0.02)])
    return gpd.GeoDataFrame(
        # Field names <= 10 characters (shapefile DBF limit).
        {"unit_name": ["Synthetic Unit 1", "Synthetic Unit 2"], "unit_code": ["SYN-1", "SYN-2"],
         "nature": ["synthetic", "synthetic"]},
        geometry=[sq(0), sq(0.02)], crs="EPSG:4326")


def drainage_geojson(path: Path) -> Path:
    _streams().to_file(path, driver="GeoJSON", engine="pyogrio")
    return path


def drainage_kml(path: Path) -> Path:
    pyogrio.write_dataframe(_streams(), path, driver="KML")
    return path


def boundaries_shp_zip(path: Path, utm: bool = True) -> Path:
    """Two synthetic polygons as a zipped shapefile (projected to UTM 43N by default)."""
    gdf = _units().to_crs(32643) if utm else _units()
    tmp = Path(tempfile.mkdtemp())
    try:
        gdf.to_file(tmp / "synthetic_units.shp", engine="pyogrio")
        with zipfile.ZipFile(path, "w") as zf:
            for f in sorted(tmp.iterdir()):
                zf.write(f, f.name)
    finally:
        shutil.rmtree(tmp)
    return path


def rainfall_csv(path: Path, days: int = 10) -> Path:
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "station", "lon", "lat", "rainfall_mm", "data_nature"])
        for i in range(days):
            w.writerow([(date(2024, 10, 1) + timedelta(days=i)).isoformat(), "SYN-STN-1",
                        77.41, 8.19, round(5 + 3 * np.sin(i), 1), "synthetic"])
    return path


def groundwater_csv(path: Path) -> Path:
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["well_id", "obs_date", "longitude", "latitude", "depth_mbgl",
                    "data_nature"])
        for i, d in enumerate(("2024-01-15", "2024-05-15", "2024-11-15")):
            w.writerow(["SYN-W1", d, 77.415, 8.185, 6.5 + i, "synthetic"])
        w.writerow(["SYN-W2", "2024-01-15", 77.425, 8.175, "dry", "synthetic"])
    return path


def wells_geojson(path: Path) -> Path:
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": Point(77.415, 8.185).__geo_interface__,
         "properties": {"well_id": "SYN-W1", "data_nature": "synthetic"}}]}
    path.write_text(json.dumps(fc))
    return path


ALL = {
    "synthetic_dem.tif": dem_geotiff,
    "synthetic_valley_dem_utm.tif": valley_dem,
    "synthetic_rainfall_grid.nc": rainfall_netcdf,
    "synthetic_drainage.geojson": drainage_geojson,
    "synthetic_drainage.kml": drainage_kml,
    "synthetic_admin_units_shp.zip": boundaries_shp_zip,
    "synthetic_rainfall.csv": rainfall_csv,
    "synthetic_groundwater.csv": groundwater_csv,
    "synthetic_wells.geojson": wells_geojson,
}


def write_all(folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = [fn(folder / name) for name, fn in ALL.items()]
    (folder / "README.md").write_text(
        "# Synthetic fixtures\n\n" + LABEL + ".\n\nGenerated by "
        "`backend/app/ingest/synthetic.py`. Shapes and values are mathematical; they do not "
        "describe real terrain, rivers, wells, rainfall, boundaries or land ownership.\n")
    return out
