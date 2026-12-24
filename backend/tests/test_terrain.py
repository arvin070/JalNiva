"""M06 terrain: algorithms against analytic surfaces, windowing, and the API. SYNTHETIC."""

import json
import math

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from app.ingest import synthetic
from app.models.auth import Role
from app.processing import raster_ops, terrain

A = "/api/v1"
RES = 30.0


def plane(gx: float, gy_north: float, n: int = 9) -> np.ndarray:
    """z rising gx m/m to the east and gy_north m/m to the north (rows run south)."""
    rows, cols = np.indices((n, n))
    return 100 + gx * cols * RES + gy_north * (n - 1 - rows) * RES


def test_slope_and_aspect_of_planes():
    s_deg, s_pct, asp, *_ = terrain.slope_aspect(plane(0.1, 0), RES, RES)
    assert np.allclose(s_deg, math.degrees(math.atan(0.1)))
    assert np.allclose(s_pct, 10.0)
    assert np.allclose(asp, 270)  # rises to the east → faces west
    *_, asp_n, _, _ = terrain.slope_aspect(plane(0, 0.05), RES, RES)
    assert np.allclose(asp_n, 180)  # rises to the north → faces south
    *_, asp_ne, _, _ = terrain.slope_aspect(plane(-0.05, -0.05), RES, RES)
    assert np.allclose(asp_ne, 45)  # falls to the north-east → faces NE


def test_flat_terrain():
    s_deg, _, asp, dzdx, dzdy = terrain.slope_aspect(np.full((5, 5), 10.0), RES, RES)
    assert np.all(s_deg == 0) and np.all(asp == -1)
    hs = terrain.hillshade(dzdx, dzdy, 315, 45)
    assert np.allclose(hs, 255 * math.cos(math.radians(45)))
    assert np.all(terrain.tri(np.full((5, 5), 10.0)) == 0)


def test_tri_relief_tpi_on_a_spike():
    z = np.full((7, 7), 10.0)
    z[3, 3] = 13.0
    assert terrain.tri(z)[2, 2] == pytest.approx(math.sqrt(8 * 9))  # centre vs 8 neighbours
    assert terrain.local_relief(z, 1)[3, 3] == pytest.approx(3.0)
    assert terrain.tpi(z, 1)[3, 3] == pytest.approx(3.0)
    pit = np.full((7, 7), 10.0)
    pit[3, 3] = 8.0
    assert terrain.tpi(pit, 1)[3, 3] == pytest.approx(-2.0)


def _write(path, z, nodata=-9999.0):
    with rasterio.open(path, "w", driver="GTiff", height=z.shape[0], width=z.shape[1],
                       count=1, dtype="float32", crs="EPSG:32643", nodata=nodata,
                       transform=from_origin(765000, 910000, RES, RES)) as dst:
        dst.write(z.astype("float32"), 1)
    return path


def test_windowed_pass_is_seamless_across_blocks(tmp_path, monkeypatch):
    dem = synthetic.valley_dem(tmp_path / "v.tif")
    names = ("slope_deg", "aspect", "tri", "local_relief")

    def run(block):
        monkeypatch.setattr(terrain, "windows",
                            lambda w, h, b=block: raster_ops.windows(w, h, b))
        outs = {n: tmp_path / f"{n}_{block}.tif" for n in names}
        terrain.focal_pass(dem, outs, radius=2, params={}, progress=lambda f: None)
        return {n: rasterio.open(p).read(1) for n, p in outs.items()}

    one, many = run(512), run(37)  # 37 does not divide 120: uneven edge blocks
    for n in names:
        assert np.array_equal(one[n], many[n]), n


def test_depressions_find_the_pit(tmp_path):
    dem = synthetic.valley_dem(tmp_path / "v.tif", pit=True)
    s = terrain.depressions(dem, tmp_path / "d.tif", tmp_path / "f.tif", min_depth_m=0.5,
                            max_cells=10**7)
    assert s["depression"]["flagged_cells"] >= 1
    assert s["depression_depth"]["max"] >= 2.0  # the 3 m pit, partly filled by neighbours


def test_contours_on_a_plane(tmp_path):
    dem = _write(tmp_path / "p.tif", plane(0.0, 0.1, n=20))  # 100 m (south edge) → 157 m
    out = tmp_path / "c.geojson"
    info = terrain.contours(dem, out, interval=10)
    fc = json.loads(out.read_text())
    levels = sorted({f["properties"]["elevation_m"] for f in fc["features"]})
    assert levels == [100.0, 110.0, 120.0, 130.0, 140.0, 150.0] and info["interval_m"] == 10
    lon, lat = fc["features"][0]["geometry"]["coordinates"][0]
    assert 77 < lon < 78 and 8 < lat < 9  # reprojected to WGS84


def test_point_sampling(tmp_path):
    dem = _write(tmp_path / "p.tif", plane(0.1, 0, n=20))
    with rasterio.open(dem) as ds:
        from pyproj import Transformer
        x, y = ds.xy(5, 7)  # centre of row 5, col 7
        lon, lat = Transformer.from_crs(32643, 4326, always_xy=True).transform(x + 15, y)
    s = terrain.sample(dem, lon, lat)
    candidates = (pytest.approx(100 + 0.1 * 7 * RES), pytest.approx(100 + 0.1 * 8 * RES))
    assert s["nearest_m"] in candidates
    assert s["bilinear_m"] == pytest.approx(100 + 0.1 * 7.5 * RES, abs=0.01)
    assert terrain.sample(dem, 70.0, 10.0) == {"inside": False}


# ---- API -------------------------------------------------------------------------------


@pytest.fixture
def env(make, api, tmp_path):
    org = make.org()
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    project = make.project(org, admin, code="KK-TER")
    pid = project["id"]
    ds = api.post(f"{A}/datasets", headers=admin, json={
        "project_id": pid, "slug": "valley", "name": "Synthetic valley", "kind": "dem",
        "source_name": "Synthetic fixture", "is_demo": True}).json()
    dem = synthetic.valley_dem(tmp_path / "synthetic_valley.tif")
    with open(dem, "rb") as fh:
        v = api.post(f"{A}/datasets/{ds['id']}/upload", headers=admin,
                     files={"file": (dem.name, fh)}).json()["version"]
    surveyor = make.user(org, Role.FIELD_SURVEYOR)
    api.post(f"{A}/projects/{pid}/members", headers=admin,
             json={"user_id": str(surveyor.id), "role": "field_surveyor"})
    return {"pid": pid, "h": admin, "s": make.login(surveyor), "dem": v}


def test_terrain_job_end_to_end(api, env):
    base = f"{A}/projects/{env['pid']}/terrain"
    r = api.post(base, headers=env["h"], json={"dem_version_id": env["dem"]["id"],
                                                "radius_m": 90, "contour_interval_m": 5})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["status"] == "succeeded", job["error"]
    types = {p["product_type"] for p in job["outputs"]["products"]}
    assert types == {"elevation", "slope_deg", "slope_pct", "aspect", "hillshade", "tri",
                     "local_relief", "tpi", "valley", "depression_depth", "depression",
                     "contours"}
    assert any("synthetic" in lim.lower() for lim in job["outputs"]["limitations"])

    stats = api.get(f"{base}/statistics", headers=env["s"], params={"job_id": job["id"]}).json()
    slope = stats["statistics"]["slope_pct"]
    assert sum(slope["distribution_pct"].values()) == pytest.approx(100, abs=0.1)
    assert stats["statistics"]["elevation"]["min"] == pytest.approx(20.0, abs=0.01)
    assert stats["statistics"]["valley"]["max"] == 1.0  # the synthetic valleys are found

    products = {p["product_type"]: p for p in
                api.get(f"{base}/products", headers=env["s"],
                        params={"job_id": job["id"]}).json()}
    layer = api.get(f"{base}/products/{products['slope_deg']['id']}/layer",
                    headers=env["s"]).json()
    assert layer["type"] == "image" and len(layer["coordinates"]) == 4
    png = api.get(layer["url"].split("?")[0], headers=env["s"])
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    contours = api.get(f"{base}/products/{products['contours']['id']}/layer",
                       headers=env["s"]).json()
    assert contours["type"] == "FeatureCollection" and contours["features"]
    tif = api.get(f"{base}/products/{products['aspect']['id']}/file", headers=env["s"])
    assert tif.content[:4] in (b"II*\x00", b"MM\x00*")


def test_elevation_queries(api, env):
    base = f"{A}/projects/{env['pid']}/terrain"
    # Outlet cell: row 119, col 60 → 765000 + 60.5*30, 910000 - 119.5*30 in UTM 43N.
    from pyproj import Transformer
    lon, lat = Transformer.from_crs(32643, 4326, always_xy=True).transform(
        765000 + 60.5 * 30, 910000 - 119.5 * 30)
    r = api.get(f"{base}/elevation", headers=env["s"],
                params={"dem_version_id": env["dem"]["id"], "lon": lon, "lat": lat}).json()
    assert r["results"][0]["nearest_m"] == pytest.approx(20.0, abs=0.01)
    assert r["results"][0]["cell_size_m"] == 30.0 and r["limitations"]
    batch = api.post(f"{base}/elevation", headers=env["s"], json={
        "dem_version_id": env["dem"]["id"], "points": [[lon, lat], [70.0, 10.0]]}).json()
    assert batch["results"][1] == {"lon": 70.0, "lat": 10.0, "inside": False}


def test_field_surveyor_cannot_run_terrain(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/terrain", headers=env["s"],
                 json={"dem_version_id": env["dem"]["id"]})
    assert r.status_code == 403


def test_geographic_dem_is_refused(api, env, tmp_path):
    ds = api.post(f"{A}/datasets", headers=env["h"], json={
        "project_id": env["pid"], "slug": "geo-dem", "name": "Geographic DEM", "kind": "dem",
        "source_name": "Synthetic fixture", "is_demo": True}).json()
    dem = synthetic.dem_geotiff(tmp_path / "synthetic_dem.tif")
    with open(dem, "rb") as fh:
        v = api.post(f"{A}/datasets/{ds['id']}/upload", headers=env["h"],
                     files={"file": (dem.name, fh)}).json()["version"]
    job = api.post(f"{A}/projects/{env['pid']}/terrain", headers=env["h"],
                   json={"dem_version_id": v["id"]}).json()
    assert job["status"] == "failed" and "projected" in job["error"]
