"""M08 drainage network on hand-built and SYNTHETIC flow models, plus the API."""

import json

import numpy as np
import pytest
from affine import Affine
from pyproj import CRS, Transformer
from shapely.geometry import LineString, box

from app.ingest import synthetic
from app.models.auth import Role
from app.processing import drainage as dr
from app.processing import hydrology as hy

A = "/api/v1"
N, RES, X0, Y0 = 120, 30.0, 765000.0, 910000.0


def tiny_network() -> hy.FlowModel:
    """5×5 grid: main channel down column 2 (exits south), tributaries from W and E join at
    row 1, another from W joins at row 3. Other cells are NoData."""
    fdir = np.zeros((5, 5), dtype="int32")
    valid = np.zeros((5, 5), bool)
    for r in range(5):
        fdir[r, 2], valid[r, 2] = 4, True              # south
    for r, c, d in [(1, 0, 1), (1, 1, 1), (1, 4, 16), (1, 3, 16), (3, 0, 1), (3, 1, 1)]:
        fdir[r, c], valid[r, c] = d, True
    dem = np.where(valid, 10.0, np.nan)
    m = hy.FlowModel(dem, dem, fdir, np.zeros((5, 5)), Affine(RES, 0, X0, 0, -RES, Y0),
                     CRS.from_epsg(32643), valid)
    down = hy.downstream_index(m)
    acc = np.zeros(25)
    for start in np.flatnonzero(valid.ravel()):    # count every cell along its flow path
        i = start
        while i >= 0:
            acc[i] += 1
            i = down[i]
    m.acc = acc.reshape(5, 5)
    return m


def test_strahler_and_shreve_rules():
    m = tiny_network()
    segs, nodes = dr.extract(m, hy.downstream_index(m), 1)
    by_start = {divmod(s.from_node, 5): s for s in segs}
    # Three first-order streams meet at (1,2) → order 2; a first-order joins it at (3,2)
    # → still 2 (only the maximum order counts unless two share it).
    assert by_start[(0, 2)].order == by_start[(1, 0)].order == by_start[(1, 4)].order == 1
    assert by_start[(1, 2)].order == 2 and by_start[(3, 2)].order == 2
    assert by_start[(3, 2)].shreve == 4
    types = {divmod(k, 5): n.node_type for k, n in nodes.items()}
    assert types[(1, 2)] == types[(3, 2)] == "confluence"
    assert types[(0, 2)] == types[(1, 0)] == "source" and types[(4, 2)] == "outlet"
    assert by_start[(1, 2)].downstream == by_start[(3, 2)].key
    assert sorted(by_start[(3, 2)].upstream) == sorted([by_start[(1, 2)].key,
                                                        by_start[(3, 0)].key])


def test_comparison_metrics():
    derived = [LineString([(0, 0), (0, 1000)])]
    near = dr.compare(derived, [LineString([(10, 0), (10, 1000)])], 20, box(-50, -50, 50, 1050))
    far = dr.compare(derived, [LineString([(100, 0), (100, 1000)])], 20, box(-200, -50, 200, 1050))
    assert near["completeness"] == pytest.approx(1) and near["correctness"] == pytest.approx(1)
    assert far["completeness"] == 0 and far["correctness"] == 0
    assert dr.compare(derived, [LineString([(5000, 0), (5000, 10)])], 20,
                      box(-50, -50, 50, 50))["available"] is False


@pytest.fixture(scope="module")
def valley(tmp_path_factory):
    m, _ = hy.build_flow_model(synthetic.valley_dem(tmp_path_factory.mktemp("d") / "v.tif"),
                               10**7)
    return m, hy.downstream_index(m)


def test_valley_network_topology(valley):
    m, down = valley
    segs, nodes = dr.extract(m, down, 1000)
    assert max(s.order for s in segs) == 2
    outlets = [s for s in segs if s.downstream is None]
    assert len(outlets) == 1 and divmod(outlets[0].cells[-1], N) == (N - 1, N // 2)
    for s in segs:
        if s.downstream is not None:
            assert segs[s.downstream].from_node == s.to_node  # joins at a confluence


def test_threshold_sensitivity_is_monotonic(valley):
    m, down = valley
    lengths = [dr.total_length_at(m, down, t) for t in (250, 500, 1000, 2000)]
    assert lengths == sorted(lengths, reverse=True) and lengths[-1] > 0


# ---- API -------------------------------------------------------------------------------


def to_ll(row, col):
    return Transformer.from_crs(32643, 4326, always_xy=True).transform(
        X0 + (col + 0.5) * RES, Y0 - (row + 0.5) * RES)


@pytest.fixture
def env(make, api, tmp_path):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-DR")["id"]

    def dataset(kind, slug, path):
        ds = api.post(f"{A}/datasets", headers=h, json={
            "project_id": pid, "slug": slug, "name": slug, "kind": kind,
            "source_name": "Synthetic fixture", "is_demo": True}).json()
        with open(path, "rb") as fh:
            v = api.post(f"{A}/datasets/{ds['id']}/upload", headers=h,
                         files={"file": (path.name, fh)}).json()["version"]
        return ds, v

    _, dem = dataset("dem", "valley", synthetic.valley_dem(tmp_path / "synthetic_v.tif"))
    # SYNTHETIC "imported river" along the main stem, 1 cell east of the DEM channel.
    ref = tmp_path / "synthetic_ref.geojson"
    ref.write_text(json.dumps({"type": "FeatureCollection", "features": [{
        "type": "Feature", "properties": {"name": "Synthetic reference stream"},
        "geometry": {"type": "LineString",
                     "coordinates": [list(to_ll(62, 60.6)), list(to_ll(118, 60.6))]}}]}))
    rds, rv = dataset("drainage", "ref-streams", ref)
    assert api.post(f"{A}/datasets/{rds['id']}/versions/{rv['id']}/load", headers=h,
                    json={"target": "drainage_lines", "name_field": "name"}).status_code == 200
    flow = api.post(f"{A}/projects/{pid}/hydrology/flow", headers=h,
                    json={"dem_version_id": dem["id"]}).json()
    ws = api.post(f"{A}/projects/{pid}/hydrology/watersheds", headers=h,
                  json={"flow_job_id": flow["id"], "max_basins": 1}).json()
    return {"pid": pid, "h": h, "flow": flow, "ws": ws, "org": org}


def run(api, env, **body):
    r = api.post(f"{A}/projects/{env['pid']}/drainage", headers=env["h"],
                 json={"flow_job_id": env["flow"]["id"], **body})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["status"] == "succeeded", job["error"]
    return job


def test_drainage_job_end_to_end(api, env):
    job = run(api, env, threshold_km2=0.9, watershed_job_id=env["ws"]["id"], tolerance_m=60)
    out = job["outputs"]
    base = f"{A}/projects/{env['pid']}/drainage"
    assert out["max_order"] == 2 and out["nodes"]["outlet"] >= 1
    assert out["comparison"]["available"] and out["comparison"]["completeness"] > 0.9
    sens = out["sensitivity"]
    assert sens["length_km_at_half_threshold"] >= sens["length_km"] >= \
        sens["length_km_at_double_threshold"]
    dens = out["density"]["per_watershed"][0]
    assert dens["drainage_density_km_per_km2"] > 0
    assert any("threshold" in w for w in job["warnings"])
    assert any("DEMONSTRATION" in w for w in job["warnings"])

    net = api.get(f"{base}/network", headers=env["h"], params={"job_id": job["id"]}).json()
    segs = net["features"]
    outlet = next(f for f in segs if f["properties"]["downstream_line_id"] is None)
    up = api.get(f"{base}/segments/{outlet['id']}/upstream", headers=env["h"]).json()
    assert len(up["features"]) == len(segs) - 1  # every other segment drains here
    src = next(f for f in segs if f["properties"]["shreve_magnitude"] == 1)
    dn = api.get(f"{base}/segments/{src['id']}/downstream", headers=env["h"]).json()
    assert dn["features"][-1]["id"] == outlet["id"]

    conf = api.get(f"{base}/nodes", headers=env["h"],
                   params={"job_id": job["id"], "node_type": "confluence"}).json()
    assert conf["features"]
    zones = api.get(f"{base}/layers/intervention_zones", headers=env["h"],
                    params={"job_id": job["id"]}).json()
    assert "Screening only" in zones["properties"]["note"]
    for f in zones["features"]:
        assert f["properties"]["strahler_order"] in (1, 2, 3) and f["properties"]["reasons"]
    corr = api.get(f"{base}/layers/drainage_corridors", headers=env["h"],
                   params={"job_id": job["id"]}).json()
    assert corr["features"][0]["geometry"]["type"] in ("Polygon", "MultiPolygon")
    summary = api.get(f"{base}/summary", headers=env["h"], params={"job_id": job["id"]}).json()
    assert summary["threshold_km2"] == 0.9


def test_threshold_controls_network_size(api, env):
    fine = run(api, env, threshold_km2=0.3, compare_reference=False)["outputs"]
    coarse = run(api, env, threshold_km2=2.0, compare_reference=False)["outputs"]
    assert fine["segments"] > coarse["segments"]
    assert fine["comparison"]["available"] is False


def test_threshold_below_two_cells_is_refused(api, env):
    job = api.post(f"{A}/projects/{env['pid']}/drainage", headers=env["h"],
                   json={"flow_job_id": env["flow"]["id"], "threshold_km2": 0.001}).json()
    assert job["status"] == "failed" and "two DEM cells" in job["error"]
