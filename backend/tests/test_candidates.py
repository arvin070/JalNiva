"""M11 candidate generation: rules (unit) and the full chain on SYNTHETIC data (API)."""

import math

import pytest
from pyproj import Transformer
from shapely.geometry import Point, box

from app.ingest import synthetic
from app.models.auth import Role
from app.siting import candidates as cs

A = "/api/v1"
X0, Y0, RES = 765000.0, 910000.0, 30.0


# ---- unit ------------------------------------------------------------------------------


def test_slope_and_range_fit():
    assert cs.slope_fit(3, [0.5, 8], [1, 5]) == 1.0
    assert cs.slope_fit(0.75, [0.5, 8], [1, 5]) == pytest.approx(0.5)
    assert cs.slope_fit(9, [0.5, 8], [1, 5]) == 0.0
    assert cs.range_fit(math.sqrt(0.3 * 25), [0.3, 25]) == pytest.approx(1.0)
    assert cs.range_fit(0.3, [0.3, 25]) == pytest.approx(0.0)
    assert cs.range_fit(30, [0.3, 25]) == 0.0


def test_score_renormalises_and_reports_missing_factors():
    c = cs.Candidate("check_dam", "stream", 0, 0, factors={"slope": 1.0, "recharge": 0.5})
    cs.score(c, {"slope": 0.5, "recharge": 0.25, "runoff": 0.25})
    assert c.score == pytest.approx(100 * (0.5 + 0.125) / 0.75, abs=0.1)
    assert c.confidence == 0.75
    assert c.evidence["indicator"]["factors_missing"] == ["runoff"]


def test_separation_dedupe_and_clustering():
    mk = lambda t, x, s, k: cs.Candidate(t, "stream", x, 0, score=s, key=k)  # noqa: E731
    kept, dropped = cs.enforce_separation(
        [mk("check_dam", 0, 50, "a"), mk("check_dam", 100, 90, "b"),
         mk("check_dam", 400, 70, "c")], 300, 10)
    assert [c.key for c in kept] == ["b", "c"] and dropped == 1  # best first, 'a' too close
    merged, removed = cs.dedupe_across_types(
        [mk("check_dam", 0, 80, "x"), mk("percolation_tank", 20, 60, "y"),
         mk("farm_pond", 500, 40, "z")], 50)
    assert removed == 1 and merged[0].alternatives == [{"structure_type": "percolation_tank",
                                                         "score": 60}]
    pts = [mk("check_dam", x, 1, str(x)) for x in (0, 500, 1000, 5000)]
    groups = cs.cluster(pts, 600)
    assert sorted(len(v) for v in groups.values()) == [1, 3]
    assert pts[0].cluster == pts[2].cluster != pts[3].cluster


# ---- API: full chain ------------------------------------------------------------------


def ll(x, y):
    return Transformer.from_crs(32643, 4326, always_xy=True).transform(x, y)


@pytest.fixture
def chain(make, api, tmp_path):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-CAND")["id"]
    base = f"{A}/projects/{pid}"
    sub = synthetic.subsurface_fixtures(tmp_path / "sub")

    def upload(kind, slug, path):
        ds = api.post(f"{A}/datasets", headers=h, json={
            "project_id": pid, "slug": slug, "name": slug, "kind": kind,
            "source_name": "Synthetic fixture", "is_demo": True}).json()
        with open(path, "rb") as fh:
            return api.post(f"{A}/datasets/{ds['id']}/upload", headers=h,
                            files={"file": (path.name, fh)}).json()["version"]

    def ok(r):
        assert r.status_code in (200, 202), r.text
        j = r.json()
        assert j.get("status", "succeeded") == "succeeded", j.get("error")
        return j

    dem = upload("dem", "valley", synthetic.valley_dem(tmp_path / "synthetic_v.tif"))
    lulc = upload("lulc", "lulc", synthetic.lulc_raster(tmp_path / "synthetic_lulc.tif"))
    rain = upload("rainfall", "rain", synthetic.rainfall_series_csv(tmp_path / "synthetic_r.csv"))
    soil = upload("soil", "soil", sub["soil"])
    wells = upload("groundwater", "wells", sub["wells"])
    flow = ok(api.post(f"{base}/hydrology/flow", headers=h, json={"dem_version_id": dem["id"]}))
    ws = ok(api.post(f"{base}/hydrology/watersheds", headers=h, json={
        "flow_job_id": flow["id"], "max_basins": 1, "subwatersheds": True,
        "sub_min_area_km2": 1.0}))
    dr = ok(api.post(f"{base}/drainage", headers=h, json={
        "flow_job_id": flow["id"], "threshold_km2": 0.3, "compare_reference": False}))
    ter = ok(api.post(f"{base}/terrain", headers=h, json={
        "dem_version_id": dem["id"], "products": ["valley", "slope_pct"], "radius_m": 90}))
    ok(api.post(f"{base}/groundwater/import", headers=h,
                json={"dataset_version_id": wells["id"], "id_column": "well_id"}))
    gwj = ok(api.post(f"{base}/soil-groundwater", headers=h, json={
        "dem_version_id": dem["id"],
        "soil": {"version_id": soil["id"], "hsg_field": "hsg", "texture_field": "texture"},
        "groundwater": {"min_wells": 6, "max_distance_m": 3000}}))
    ok(api.post(f"{base}/rainfall/import", headers=h,
                json={"dataset_version_id": rain["id"], "station_column": "station"}))
    basin = next(f for f in api.get(f"{base}/watersheds", headers=h,
                                    params={"job_id": ws["id"]}).json()["features"]
                 if f["properties"]["level"] == "basin")
    ro = ok(api.post(f"{base}/runoff/estimate", headers=h, json={
        "watershed_ids": [basin["id"]], "rainfall": {"mode": "event", "depth_mm": 100},
        "cn": {"composition": [{"land_use": "row_crops_straight_good", "hsg": "C",
                                "fraction": 1}]}}))
    # A high-severity flood zone over the south-west quarter (synthetic).
    flood = box(*ll(X0, Y0 - 120 * RES), *ll(X0 + 50 * RES, Y0 - 80 * RES))
    api.post(f"{base}/layers/hazard-zones", headers=h, json={
        "type": "Feature", "geometry": flood.__geo_interface__,
        "properties": {"hazard_type": "flood", "severity": "high", "is_demo": True}})
    params = {"drainage_job_id": dr["id"], "watershed_job_id": ws["id"],
              "terrain_job_id": ter["id"], "groundwater_job_id": gwj["id"],
              "runoff_result_id": ro["id"],
              "lulc": {"version_id": lulc["id"],
                       # West = permeable sandy loam, east = clay: farm ponds suit the east.
                       "class_map": {"1": "agriculture", "2": "agriculture", "9": "built_up"}},
              "rules": {"recharge_structure": {"min_recharge_index": 0.3},
                        "percolation_tank": {"min_recharge_index": 0.0,
                                             "min_infiltration_index": 0.0,
                                             "slope_pct": [0.0, 8.0]}}}
    return {"pid": pid, "h": h, "base": base, "params": params, "flood": flood}


def generate(api, chain, **over):
    r = api.post(f"{chain['base']}/candidates/generate", headers=chain["h"],
                 json={**chain["params"], **over})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["status"] == "succeeded", job["error"]
    return job


def to_m(lon, lat):
    return Transformer.from_crs(4326, 32643, always_xy=True).transform(lon, lat)


def test_candidates_end_to_end(api, chain):
    job = generate(api, chain)
    out = job["outputs"]
    assert out["candidates"].get("check_dam", 0) > 0 and out["candidates"].get("farm_pond", 0) > 0
    assert any(k.startswith("hazard_flood_high") for t in out["excluded"].values() for k in t)
    fc = api.get(f"{chain['base']}/candidates", headers=chain["h"],
                 params={"job_id": job["id"]}).json()
    feats = fc["features"]
    assert fc["total"] == out["total"] and "not an engineering" in fc["note"].lower()
    codes = [f["properties"]["candidate_code"] for f in feats]
    assert len(set(codes)) == len(codes)
    by_type: dict[str, list] = {}
    for f in feats:
        p = f["properties"]
        assert 0 <= p["preliminary_suitability"] <= 100 and p["cluster"]
        assert "land_status_unverified" in p["flags"] and "demonstration_data" in p["flags"]
        assert not chain["flood"].contains(Point(f["geometry"]["coordinates"]))
        by_type.setdefault(p["structure_type"], []).append(to_m(*f["geometry"]["coordinates"]))
        if p["structure_type"] == "farm_pond":
            assert p["method"] == "area"
    for t, pts in by_type.items():
        sep = out["min_separation_m"][t]
        for i, a in enumerate(pts):
            for b in pts[i + 1:]:
                assert math.dist(a, b) >= sep - 1e-6, t

    cd = next(f for f in feats if f["properties"]["structure_type"] == "check_dam")
    d = api.get(f"{chain['base']}/candidates/{cd['id']}", headers=chain["h"]).json()["properties"]
    ev = d["evidence"]
    assert ev["stream_order"] in (1, 2, 3) and ev["upstream_area_km2"] > 0
    assert ev["runoff_mm"] > 0 and ev["watershed"]["code"]
    assert set(ev["sources"]) >= {"drainage_job_id", "groundwater_job_id", "runoff_result_id",
                                  "lulc", "dem"}
    assert "slope" in d["indicators"]["factors"]

    clusters = api.get(f"{chain['base']}/candidates/clusters", headers=chain["h"],
                       params={"job_id": job["id"]}).json()
    assert sum(f["properties"]["candidates"] for f in clusters["features"]) == out["total"]
    top = api.get(f"{chain['base']}/candidates", headers=chain["h"],
                  params={"job_id": job["id"], "structure_type": "check_dam",
                          "min_score": 50}).json()
    assert all(f["properties"]["preliminary_suitability"] >= 50 for f in top["features"])


def test_landuse_constraint_excludes_candidates(api, chain):
    out = generate(api, chain, structure_types=["farm_pond"],
                   rules={"farm_pond": {"allowed_landuse": ["barren"]}})["outputs"]
    assert out["candidates"].get("farm_pond", 0) == 0
    assert out["excluded"]["farm_pond"]["landuse_agriculture"] > 0


def test_generation_is_deterministic(api, chain):
    a = generate(api, chain, structure_types=["check_dam"])
    b = generate(api, chain, structure_types=["check_dam"])
    fa = api.get(f"{chain['base']}/candidates", headers=chain["h"],
                 params={"job_id": a["id"]}).json()["features"]
    fb = api.get(f"{chain['base']}/candidates", headers=chain["h"],
                 params={"job_id": b["id"]}).json()["features"]
    key = lambda f: (f["properties"]["candidate_code"], f["geometry"]["coordinates"])  # noqa
    assert [key(f) for f in fa] == [key(f) for f in fb]


def test_separation_is_configurable(api, chain):
    near = generate(api, chain, structure_types=["check_dam"],
                    min_separation_m={"check_dam": 100})["outputs"]["candidates"]["check_dam"]
    far = generate(api, chain, structure_types=["check_dam"],
                   min_separation_m={"check_dam": 1000})["outputs"]["candidates"]["check_dam"]
    assert near > far >= 1


def test_unmapped_landuse_and_bad_rules_are_refused(api, chain):
    p = {**chain["params"], "lulc": {"version_id": chain["params"]["lulc"]["version_id"],
                                     "class_map": {"1": "agriculture"}}}
    job = api.post(f"{chain['base']}/candidates/generate", headers=chain["h"], json=p).json()
    assert job["status"] == "failed" and "without a land-use category" in job["error"]
    r = api.post(f"{chain['base']}/candidates/generate", headers=chain["h"],
                 json={**chain["params"], "rules": {"check_dam": {"bogus": 1}}})
    assert r.status_code == 422
