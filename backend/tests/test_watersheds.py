"""M07 watershed delineation on SYNTHETIC valley DEMs (kernels + API against PostGIS)."""

import numpy as np
import pytest
from pyproj import Transformer

from app.ingest import synthetic
from app.models.auth import Role
from app.processing import hydrology as hy

A = "/api/v1"
N, RES, X0, Y0 = 120, 30.0, 765000.0, 910000.0


def lonlat(row: float, col: float) -> tuple[float, float]:
    return Transformer.from_crs(32643, 4326, always_xy=True).transform(
        X0 + (col + 0.5) * RES, Y0 - (row + 0.5) * RES)


# ---- kernels ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    dem = synthetic.valley_dem(tmp_path_factory.mktemp("h") / "v.tif")
    m, stats = hy.build_flow_model(dem, 10**7)
    return m, stats, hy.downstream_index(m)


def test_conditioning_removes_the_pit(model):
    m, stats, _ = model
    assert stats["cells_raised_by_filling"] >= 1 and stats["max_fill_depth_m"] >= 2.0
    r, c = N // 2 + 20, N // 2 + 25
    assert m.acc[r, c] >= 1 and m.fdir[r, c] in hy.DIRMAP  # the pit now drains


def test_main_outlet_collects_the_basin(model):
    m, _, down = model
    term = hy.terminal_outlets(m, down, 1000, 5)
    assert divmod(term[0], N) == (N - 1, N // 2)
    # The rim's outer slopes drain to the NoData "sea" ring, so ~92% drains here.
    assert m.acc.flat[term[0]] > 0.9 * m.valid.sum()


def test_incremental_labels_partition_the_basin(model):
    m, _, down = model
    outlets = hy.terminal_outlets(m, down, 1000, 1) + hy.junction_outlets(m, down, 1000, 10)
    lab = hy.label_basins(m, outlets, down)
    counts = np.bincount(lab.ravel(), minlength=len(outlets) + 1)
    # Every sub-outlet lies inside the main basin, so the incremental units partition it.
    assert counts[1:].sum() == m.acc.flat[outlets[0]]
    for k, idx in enumerate(outlets, start=1):
        assert lab.flat[idx] == k


def test_snapping_moves_to_the_channel(model):
    m, _, _ = model
    r, c, dist, ok = hy.snap(m, 90, 63, 120, 500)  # 3 cells east of the main stem
    assert ok and c == N // 2 and dist == pytest.approx(90, abs=31)
    r2, c2, d2, ok2 = hy.snap(m, 30, 100, 30, 10**6)  # nothing that large nearby
    assert not ok2 and (r2, c2, d2) == (30, 100, 0.0)


# ---- API -------------------------------------------------------------------------------


def _upload(api, h, pid, path, slug):
    ds = api.post(f"{A}/datasets", headers=h, json={
        "project_id": pid, "slug": slug, "name": slug, "kind": "dem",
        "source_name": "Synthetic fixture", "is_demo": True}).json()
    with open(path, "rb") as fh:
        return api.post(f"{A}/datasets/{ds['id']}/upload", headers=h,
                        files={"file": (path.name, fh)}).json()["version"]


@pytest.fixture
def env(make, api, tmp_path):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-WS")["id"]
    v = _upload(api, h, pid, synthetic.valley_dem(tmp_path / "synthetic_valley.tif"), "valley")
    flow = api.post(f"{A}/projects/{pid}/hydrology/flow", headers=h,
                    json={"dem_version_id": v["id"]}).json()
    assert flow["status"] == "succeeded", flow["error"]
    return {"pid": pid, "h": h, "flow": flow, "dem": v, "tmp": tmp_path}


def test_flow_job_outputs(api, env):
    out = env["flow"]["outputs"]
    assert set(out["products"]) == {"conditioned_dem", "flow_direction", "flow_accumulation"}
    assert out["conditioning"]["cells_raised_by_filling"] >= 1
    prods = api.get(f"{A}/projects/{env['pid']}/terrain/products", headers=env["h"],
                    params={"job_id": env["flow"]["id"]}).json()
    assert {p["product_type"] for p in prods} == set(out["products"])


def delineate(api, env, **body):
    r = api.post(f"{A}/projects/{env['pid']}/hydrology/watersheds", headers=env["h"],
                 json={"flow_job_id": env["flow"]["id"], **body})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["status"] == "succeeded", job["error"]
    return job


def test_automatic_basins_with_subwatersheds(api, env):
    job = delineate(api, env, basin_min_area_km2=1.0, max_basins=1, subwatersheds=True,
                    sub_min_area_km2=1.0)
    fc = api.get(f"{A}/projects/{env['pid']}/watersheds", headers=env["h"],
                 params={"job_id": job["id"]}).json()
    feats = {f["properties"]["code"]: f for f in fc["features"]}
    basin = next(f for f in feats.values() if f["properties"]["level"] == "basin")
    subs = [f for f in feats.values() if f["properties"]["level"] == "sub-watershed"]
    p = basin["properties"]
    assert p["is_complete"] is True, p["flags"]
    assert p["area_km2"] > 0.9 * 13929 * 900 / 1e6
    assert p["drainage_meta"]["outlet_cell"] == [N - 1, N // 2]
    assert p["elevation_stats"]["outlet_m"] == pytest.approx(20.0, abs=0.01)
    assert len(subs) >= 2  # the two tributaries above the confluence

    # Incremental areas of the basin and everything upstream add up to the basin area.
    up = api.get(f"{A}/projects/{env['pid']}/watersheds/{basin['id']}/upstream",
                 headers=env["h"]).json()["features"]
    total_inc = p["incremental_area_km2"] + sum(f["properties"]["incremental_area_km2"]
                                                 for f in up)
    assert total_inc == pytest.approx(p["area_km2"], rel=1e-6)
    sub = subs[0]
    down = api.get(f"{A}/projects/{env['pid']}/watersheds/{sub['id']}/downstream",
                   headers=env["h"]).json()["features"]
    assert down[-1]["id"] == basin["id"]
    assert sub["properties"]["parent_id"] is not None


def test_user_outlet_is_snapped_and_queried(api, env):
    lon, lat = lonlat(90, 63)
    job = delineate(api, env, outlets=[{"lon": lon, "lat": lat, "name": "Check dam A"}],
                    snap_distance_m=150)
    w = job["outputs"]["watersheds"][0]
    detail = api.get(f"{A}/projects/{env['pid']}/watersheds/{w['id']}", headers=env["h"]).json()
    meta = detail["properties"]["drainage_meta"]
    assert detail["properties"]["name"] == "Check dam A"
    assert meta["snapped"] is True and meta["outlet_cell"][1] == N // 2
    assert "outlet_moved" in w["flags"]  # moved 3 cells (> 2 cells)
    at = api.get(f"{A}/projects/{env['pid']}/watersheds/at", headers=env["h"],
                 params={"job_id": job["id"], "lon": lonlat(40, 60)[0],
                         "lat": lonlat(40, 60)[1]}).json()
    assert at["watershed"]["id"] == w["id"]


def test_outlet_outside_dem_is_rejected(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/hydrology/watersheds", headers=env["h"], json={
        "flow_job_id": env["flow"]["id"], "outlets": [{"lon": 70.0, "lat": 10.0}]}).json()
    assert r["status"] == "failed" and "outside the DEM" in r["error"]


def test_truncated_dem_is_flagged_incomplete(api, env):
    v = _upload(api, env["h"], env["pid"],
                synthetic.valley_dem(env["tmp"] / "synthetic_open.tif", ridge=False), "open")
    flow = api.post(f"{A}/projects/{env['pid']}/hydrology/flow", headers=env["h"],
                    json={"dem_version_id": v["id"]}).json()
    job = api.post(f"{A}/projects/{env['pid']}/hydrology/watersheds", headers=env["h"],
                   json={"flow_job_id": flow["id"], "max_basins": 1}).json()
    w = job["outputs"]["watersheds"][0]
    assert w["is_complete"] is False and "incomplete_catchment" in w["flags"]
    assert any("touch the DEM edge" in x for x in job["warnings"])
