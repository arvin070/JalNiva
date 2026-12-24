"""M10 soil and groundwater analysis (pure functions + API). All inputs are SYNTHETIC."""

from datetime import date

import numpy as np
import pytest

from app.hydro import groundwater as gw
from app.ingest import synthetic
from app.models.auth import Role

A = "/api/v1"


def test_drastic_ratings():
    d = gw.depth_rating(np.array([0.5, 3.0, 8.0, 12.0, 20.0, 25.0, 40.0]))
    assert d.tolist() == [10, 9, 7, 5, 3, 2, 1]
    assert gw.slope_rating(np.array([1, 4, 10, 15, 30])).tolist() == [10, 9, 5, 3, 1]
    assert gw.soil_media_rating("Sandy loam") == 6 and gw.soil_media_rating("clay loam") == 3
    assert gw.soil_media_rating("laterite") is None  # not in the DRASTIC table
    assert gw.soil_media_rating("clay") is None      # shrink/swell unknown


def test_idw_exact_at_points_and_distance_cutoff():
    px, py, pv = np.array([0.0, 100.0]), np.array([0.0, 0.0]), np.array([2.0, 6.0])
    e, sp, nd = gw.idw(px, py, pv, np.array([0.0, 50.0, 10_000.0]), np.array([0.0, 0, 0]),
                       2.0, max_distance=500)
    assert e[0] == pytest.approx(2.0) and e[1] == pytest.approx(4.0)
    assert np.isnan(e[2]) and nd[2] == pytest.approx(9900)
    assert sp[1] == pytest.approx(2.0)  # neighbours 2 and 6, equal weights


def test_leave_one_out_on_a_linear_field():
    rng = np.random.RandomState(0)
    px, py = rng.uniform(0, 1000, 12), rng.uniform(0, 1000, 12)
    pv = 0.01 * px + 3
    v = gw.leave_one_out(px, py, pv)
    assert v["n"] == 12 and 0 < v["rmse"] < 5


def test_sufficiency_rules():
    ok, _ = gw.sufficient(np.array([0, 1000, 0, 1000, 500, 200.0]),
                          np.array([0, 0, 1000, 1000, 500, 800.0]), 6, 1e6)
    assert ok
    few, why = gw.sufficient(np.array([0, 10.0]), np.array([0, 10.0]), 6, 1e6)
    assert not few and "at least 6" in why
    clustered, why2 = gw.sufficient(np.arange(6.0), np.array([0, 1, 0, 1, 0, 1.0]), 6, 1e8)
    assert not clustered and "clustered" in why2


def test_weighted_overlay_renormalises_missing_factors():
    a, b = np.array([[1.0, np.nan]]), np.array([[0.0, 0.5]])
    idx, meta = gw.weighted_overlay({"a": a, "b": b, "c": None}, {"a": 3, "b": 1, "c": 1})
    assert idx[0, 0] == pytest.approx(0.75) and idx[0, 1] == pytest.approx(0.5)
    assert meta["missing"] == ["c"] and meta["weight_coverage"][0, 1] == pytest.approx(0.2)
    assert gw.classify(np.array([0.1, 0.5, 0.95, np.nan])).tolist() == [1, 3, 5, 0]


def test_well_seasons_fluctuation_and_trend():
    recs = [(date(y, 5, 1), 6.0 + 0.2 * (y - 2015)) for y in range(2015, 2021)] + \
           [(date(y, 11, 1), 4.0) for y in range(2015, 2020)]
    s = gw.well_seasons(recs, (4, 5), (11, 12))
    assert s["years"][0]["fluctuation_m"] == pytest.approx(2.0)
    assert s["trend"]["direction"] == "deepening"
    assert s["trend"]["pre_monsoon_depth_change_m_per_year"] == pytest.approx(0.2)
    assert s["years_missing_a_season"] == [2020]


# ---- API -----------------------------------------------------------------------------------


@pytest.fixture
def env(make, api, tmp_path):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-GW")["id"]
    fx = synthetic.subsurface_fixtures(tmp_path / "sub")

    def upload(kind, slug, path):
        ds = api.post(f"{A}/datasets", headers=h, json={
            "project_id": pid, "slug": slug, "name": slug, "kind": kind,
            "source_name": "Synthetic fixture", "is_demo": True}).json()
        with open(path, "rb") as fh:
            r = api.post(f"{A}/datasets/{ds['id']}/upload", headers=h,
                         files={"file": (path.name, fh)})
        assert r.status_code == 201, r.text
        return r.json()["version"]

    v = {"dem": upload("dem", "valley", synthetic.valley_dem(tmp_path / "synthetic_v.tif")),
         "soil": upload("soil", "soil", fx["soil"]),
         "geology": upload("geology", "geology", fx["geology"]),
         "wells": upload("groundwater", "wells", fx["wells"]),
         "infil": upload("infiltration", "infil", fx["infiltration"])}
    r = api.post(f"{A}/projects/{pid}/groundwater/import", headers=h,
                 json={"dataset_version_id": v["wells"]["id"], "id_column": "well_id"})
    assert r.status_code == 200 and r.json()["imported"] == 96, r.text
    r = api.post(f"{A}/projects/{pid}/infiltration/import", headers=h,
                 json={"dataset_version_id": v["infil"]["id"], "id_column": "site",
                       "method_column": "method"})
    assert r.json()["imported"] == 3
    return {"pid": pid, "h": h, "v": v}


def run(api, env, **body):
    r = api.post(f"{A}/projects/{env['pid']}/soil-groundwater", headers=env["h"],
                 json={"dem_version_id": env["v"]["dem"]["id"], **body})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["status"] == "succeeded", job["error"]
    return job


def test_wells_endpoint(api, env):
    fc = api.get(f"{A}/projects/{env['pid']}/groundwater/wells", headers=env["h"]).json()
    assert len(fc["features"]) == 8
    p = fc["features"][0]["properties"]
    assert p["years"][0]["fluctuation_m"] == pytest.approx(2.0)
    assert p["trend"]["direction"] == "deepening"


def test_full_layers_with_validation_and_survey_needs(api, env):
    job = run(api, env,
              soil={"version_id": env["v"]["soil"]["id"], "hsg_field": "hsg",
                    "texture_field": "texture", "permeability_field": "perm_mm_h"},
              geology={"version_id": env["v"]["geology"]["id"], "field": "rock",
                       "class_map": {"SYN-gneiss": "low", "SYN-alluvium": "high"},
                       "source": "Synthetic test classes"},
              groundwater={"min_wells": 6, "max_distance_m": 1500},
              infiltration={"max_distance_m": 800})  # grid is 3.6 km wide
    out = job["outputs"]
    rep = out["report"]
    assert rep["groundwater"]["interpolated"] is True
    assert rep["groundwater"]["validation"]["n"] == 8
    assert rep["infiltration_tests"]["interpolated"] is False  # only 3 tests
    assert "at least 6" in rep["infiltration_tests"]["reason"]
    assert set(out["factors"]["recharge"]["used"]) == {"soil", "slope", "geology",
                                                       "depth_to_water"}
    assert out["factors"]["vulnerability_drastic"] == ["D", "S", "T"]
    assert "not a recharge volume" in out["disclaimer"]
    assert rep["missing_observations"]["no_soil_hydrologic_group"] > 0  # the gap strip
    assert "no_infiltration_test_nearby" in rep["missing_observations"]
    assert any("DEMONSTRATION" in lim for lim in out["limitations"])

    prods = {p["product_type"]: p for p in api.get(
        f"{A}/projects/{env['pid']}/terrain/products", headers=env["h"],
        params={"job_id": job["id"]}).json()}
    assert {"infiltration_suitability", "recharge_potential_index",
            "vulnerability_partial_drastic", "gw_depth_mbgl", "gw_depth_spread_m",
            "gw_distance_to_well_m", "survey_needs"} <= set(prods)
    rp = prods["recharge_potential_index"]["stats"]
    assert 0 <= rp["min"] <= rp["max"] <= 1
    depth = prods["gw_depth_mbgl"]["stats"]
    assert 3.5 <= depth["min"] and depth["max"] <= 13.5  # within observed well means
    survey = api.get(f"{A}/projects/{env['pid']}/terrain/products/"
                     f"{prods['survey_needs']['id']}/layer", headers=env["h"]).json()
    assert {f["properties"]["reason"] for f in survey["features"]} >= {
        "no_soil_hydrologic_group", "no_infiltration_test_nearby"}
    summary = api.get(f"{A}/projects/{env['pid']}/soil-groundwater/{job['id']}",
                      headers=env["h"]).json()
    assert summary["params_hash"] and len(summary["inputs"]) == 3


def test_insufficient_wells_are_not_interpolated(api, env):
    job = run(api, env, groundwater={"min_wells": 20})
    out = job["outputs"]
    assert out["report"]["groundwater"]["interpolated"] is False
    assert "gw_depth_mbgl" not in out["products"]
    assert "depth_to_water" in out["factors"]["recharge"]["missing"]
    assert out["factors"]["vulnerability_drastic"] == ["T"]
    assert any("not interpolated" in w for w in job["warnings"])


def test_geology_needs_source_and_full_class_map(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/soil-groundwater", headers=env["h"], json={
        "dem_version_id": env["v"]["dem"]["id"],
        "geology": {"version_id": env["v"]["geology"]["id"], "field": "rock",
                    "class_map": {"SYN-gneiss": "low"}, "source": "Synthetic"}}).json()
    assert r["status"] == "failed" and "without a permeability class" in r["error"]
