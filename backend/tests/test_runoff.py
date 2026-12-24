"""M09 rainfall statistics and SCS-CN runoff. Rainfall and terrain are SYNTHETIC."""


import math
from datetime import date, timedelta

import numpy as np
import pytest

from app.core.exceptions import ValidationAppError
from app.hydro import rainfall as rf
from app.hydro import scs
from app.ingest import synthetic
from app.models.auth import Role

A = "/api/v1"


# ---- SCS-CN ------------------------------------------------------------------------------


def test_scs_textbook_values():
    assert scs.retention_mm(80) == pytest.approx(63.5)
    assert scs.runoff_mm(100, 80) == pytest.approx(87.3 ** 2 / (87.3 + 63.5), rel=1e-6)
    assert scs.runoff_mm(10, 80) == 0.0           # below initial abstraction (12.7 mm)
    assert scs.runoff_mm(50, 100) == pytest.approx(50)


def test_amc_and_lambda_conversions():
    assert scs.amc_adjust(80, "I") == pytest.approx(4.2 * 80 / (10 - 0.058 * 80))
    assert scs.amc_adjust(80, "III") == pytest.approx(23 * 80 / (10 + 0.13 * 80))
    s05 = scs.retention_mm(80, 0.05)                # Hawkins et al. 2002
    assert s05 == pytest.approx(1.33 * 2.5 ** 1.15 * 25.4, rel=1e-6)
    assert scs.amc_from_antecedent(10) == "I" and scs.amc_from_antecedent(60) == "III"
    assert scs.amc_from_antecedent(40) == "II"


def test_curve_number_lookup_and_overrides():
    assert scs.cn_lookup("woods_good", "B") == (55.0, scs.SOURCE)
    with pytest.raises(ValidationAppError, match="not covered by TR-55"):
        scs.cn_lookup("paddy", "C")
    with pytest.raises(ValidationAppError, match="needs a source"):
        scs.cn_lookup("paddy", "C", {"paddy": {"C": 85}})
    assert scs.cn_lookup("paddy", "C", {"paddy": {"C": 85, "source": "local study X"}}) == \
        (85.0, "local study X")
    with pytest.raises(ValidationAppError, match="sum to 1"):
        scs.components([{"land_use": "woods_good", "hsg": "B", "fraction": 0.4}], None)


def test_component_wise_runoff_differs_from_weighted_cn():
    comps = scs.components([{"land_use": "woods_good", "hsg": "A", "fraction": 0.5},
                            {"land_use": "impervious", "hsg": "A", "fraction": 0.5}], None)
    r = scs.event(60, comps)
    weighted = scs.runoff_mm(60, r["weighted_cn_amc_ii"])
    assert r["runoff_mm"] == pytest.approx(0.5 * scs.runoff_mm(60, 30) + 0.5 *
                                           scs.runoff_mm(60, 98), rel=1e-4)
    assert abs(r["runoff_mm"] - weighted) > 1  # non-linearity is material


def test_daily_series_uses_antecedent_moisture():
    comps = scs.components([{"land_use": "pasture_fair", "hsg": "C", "fraction": 1}], None)
    dry = scs.daily_series([(0, 0)] * 5 + [(0, 50)], comps)
    wet = scs.daily_series([(0, 15)] * 5 + [(0, 50)], comps)
    assert dry["amc_days"]["I"] == 6 and wet["amc_days"]["III"] >= 1
    assert wet["runoff_mm"] > dry["runoff_mm"]


# ---- rainfall statistics ---------------------------------------------------------------


def series(years=12):
    rng = np.random.RandomState(1)
    out, d = [], date(2000, 1, 1)
    while d.year < 2000 + years:
        out.append((d, round(float(rng.exponential(5)), 1) if rng.rand() < 0.3 else 0.0))
        d += timedelta(days=1)
    return out


def test_annual_and_seasonal_totals_are_consistent():
    s = rf.analyse(series())
    for y in s["years"]:
        assert sum(y["seasons_mm"].values()) == pytest.approx(y["total_mm"], abs=0.5)
    assert s["annual"]["n"] == 12 and s["extremes"]["available"]
    assert rf.percentile([1, 2, 3, 4], 50) == np.percentile([1, 2, 3, 4], 50)


def test_incomplete_years_are_excluded_not_filled():
    data = [x for x in series(3) if not (x[0].year == 2001 and x[0].month in (6, 7, 8, 9))]
    s = rf.analyse(data)
    y2001 = next(y for y in s["years"] if y["year"] == 2001)
    assert y2001["complete"] is False and y2001["seasons_mm"]["sw_monsoon"] is None
    assert s["annual"]["n"] == 2 and {"period": "2001", "completeness":
                                      y2001["completeness"]} in s["incomplete_periods"]


def test_gumbel_matches_formula_and_needs_ten_years():
    ams = [80, 95, 102, 110, 70, 130, 88, 99, 120, 105, 91, 140]
    g = rf.gumbel(ams)
    mean, sd = np.mean(ams), np.std(ams, ddof=1)
    alpha = math.sqrt(6) * sd / math.pi
    x10 = mean - 0.5772156649 * alpha - alpha * math.log(-math.log(0.9))
    assert next(r for r in g["return_levels"] if r["return_period_years"] == 10)[
        "depth_mm"] == pytest.approx(x10, abs=0.05)
    assert rf.gumbel(ams[:9])["available"] is False


def test_scenarios_are_ordered():
    s = rf.analyse(series())
    sc = rf.scenarios(s, {"dry": 20, "normal": 50, "heavy": 80})
    a = sc["annual_mm"]
    assert a["dry"] <= a["normal"] <= a["heavy"] and sc["caution"]  # 12 < 30 years
    y = rf.representative_year(s, "ne_monsoon", 50)
    assert 2000 <= y < 2012


# ---- API ---------------------------------------------------------------------------------


@pytest.fixture
def env(make, api, tmp_path):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-RUN")["id"]

    def upload(kind, slug, path):
        ds = api.post(f"{A}/datasets", headers=h, json={
            "project_id": pid, "slug": slug, "name": slug, "kind": kind,
            "source_name": "Synthetic fixture", "is_demo": True}).json()
        with open(path, "rb") as fh:
            return api.post(f"{A}/datasets/{ds['id']}/upload", headers=h,
                            files={"file": (path.name, fh)}).json()["version"]

    dem = upload("dem", "valley", synthetic.valley_dem(tmp_path / "synthetic_v.tif"))
    rain = upload("rainfall", "rain", synthetic.rainfall_series_csv(tmp_path / "synthetic_r.csv"))
    lulc = upload("lulc", "lulc", synthetic.lulc_raster(tmp_path / "synthetic_lulc.tif"))
    flow = api.post(f"{A}/projects/{pid}/hydrology/flow", headers=h,
                    json={"dem_version_id": dem["id"]}).json()
    ws = api.post(f"{A}/projects/{pid}/hydrology/watersheds", headers=h, json={
        "flow_job_id": flow["id"], "max_basins": 1, "subwatersheds": True,
        "sub_min_area_km2": 1.0}).json()
    fc = api.get(f"{A}/projects/{pid}/watersheds", headers=h,
                 params={"job_id": ws["id"]}).json()["features"]
    basin = next(f for f in fc if f["properties"]["level"] == "basin")
    sub = next(f for f in fc if f["properties"]["level"] == "sub-watershed")
    imp = api.post(f"{A}/projects/{pid}/rainfall/import", headers=h,
                   json={"dataset_version_id": rain["id"], "station_column": "station"})
    assert imp.status_code == 200, imp.text
    surveyor = make.user(org, Role.FIELD_SURVEYOR)
    api.post(f"{A}/projects/{pid}/members", headers=h,
             json={"user_id": str(surveyor.id), "role": "field_surveyor"})
    return {"pid": pid, "h": h, "basin": basin, "sub": sub, "lulc": lulc, "imp": imp.json(),
            "s": make.login(surveyor), "rain_path": tmp_path / "synthetic_r.csv"}


COMP = [{"land_use": "woods_good", "hsg": "B", "fraction": 0.5},
        {"land_use": "row_crops_straight_good", "hsg": "C", "fraction": 0.5}]


def estimate(api, env, **body):
    return api.post(f"{A}/projects/{env['pid']}/runoff/estimate", headers=env["h"], json=body)


def test_rainfall_import_and_stats(api, env):
    assert env["imp"]["imported"] == sum(1 for _ in open(env["rain_path"])) - 1
    st = api.get(f"{A}/projects/{env['pid']}/rainfall/stats", headers=env["s"]).json()
    assert st["station_id"] == "SYN-STN-A" and st["annual"]["n"] == 12
    assert len(st["charts"]["monthly_mean_mm"]) == 12
    sc = api.get(f"{A}/projects/{env['pid']}/rainfall/scenarios", headers=env["s"]).json()
    assert sc["seasonal_mm"]["ne_monsoon"]["dry"] <= sc["seasonal_mm"]["ne_monsoon"]["heavy"]


def test_event_runoff_breakdown_and_no_double_counting(api, env):
    r = estimate(api, env, watershed_ids=[env["basin"]["id"], env["sub"]["id"]],
                 rainfall={"mode": "event", "depth_mm": 100}, cn={"composition": COMP})
    assert r.status_code == 200, r.text
    out = r.json()
    basin = next(w for w in out["watersheds"] if w["id"] == env["basin"]["id"])
    agg = out["aggregate"]
    # The sub-watershed lies inside the basin: the aggregate equals the basin, not the sum.
    assert agg["area_km2"] == pytest.approx(basin["area_km2"], rel=1e-9)
    assert agg["runoff_volume_m3"] == pytest.approx(basin["runoff_volume_m3"], rel=1e-6)
    assert out["aggregate"]["nested_selections"]
    expected = 0.5 * scs.runoff_mm(100, 55) + 0.5 * scs.runoff_mm(100, 85)
    assert basin["runoff_mm"] == pytest.approx(expected, abs=0.01)
    assert basin["rainfall_volume_m3"] == pytest.approx(100 / 1000 * basin["area_km2"] * 1e6,
                                                        rel=1e-6)
    lo, hi = basin["uncertainty"]["runoff_mm"]
    assert lo <= basin["runoff_mm"] <= hi
    assert out["sensitivity"][0]["swing_mm"] >= out["sensitivity"][-1]["swing_mm"]
    assert "not groundwater recharge" in out["disclaimer"]
    stored = api.get(f"{A}/projects/{env['pid']}/runoff/results/{out['id']}",
                     headers=env["s"]).json()
    assert stored["params_hash"] and stored["aggregate"] == agg


def test_event_scenarios_from_station(api, env):
    heavy = estimate(api, env, watershed_ids=[env["basin"]["id"]],
                     rainfall={"mode": "event", "scenario": "heavy"}, cn={"composition": COMP})
    dry = estimate(api, env, watershed_ids=[env["basin"]["id"]],
                   rainfall={"mode": "event", "scenario": "dry"}, cn={"composition": COMP})
    assert heavy.status_code == 200, heavy.text
    assert heavy.json()["rainfall"]["depth_mm"] >= dry.json()["rainfall"]["depth_mm"]
    t10 = estimate(api, env, watershed_ids=[env["basin"]["id"]],
                   rainfall={"mode": "event", "return_period": 10}, cn={"composition": COMP})
    assert t10.status_code == 200 and "Gumbel" in t10.json()["rainfall"]["source"]


def test_seasonal_water_availability(api, env):
    r = estimate(api, env, watershed_ids=[env["basin"]["id"]], amc="auto",
                 rainfall={"mode": "season", "season": "ne_monsoon"}, cn={"composition": COMP})
    assert r.status_code == 200, r.text
    out = r.json()
    w = out["watersheds"][0]
    assert len(w["years"]) == 12
    assert w["runoff_mm"]["dependable_75pct"] <= w["runoff_mm"]["median"] <= \
        w["runoff_mm"]["heavy"]
    assert out["kind"] == "long-term seasonal water availability"
    # stored under the kind M21/M22/M32 read (regression: it was "runoff_season")
    stored = api.get(f"{A}/projects/{env['pid']}/analysis-results/{out['id']}",
                     headers=env["h"]).json()
    assert stored["kind"] == "runoff_seasonal"
    assert any("Gross runoff" in a for a in out["assumptions"])


def test_layers_composition_and_unmapped_classes(api, env):
    layers = {"landuse_version_id": env["lulc"]["id"], "default_hsg": "C",
              "class_map": {"1": "woods_good", "2": "pasture_fair"}}
    bad = estimate(api, env, watershed_ids=[env["basin"]["id"]],
                   rainfall={"mode": "event", "depth_mm": 80}, cn={"layers": layers})
    # Class 9 (cols 110–119) overlaps the basin, whose divide is at col 116: refused.
    assert bad.status_code == 422
    assert "9" in bad.json()["error"]["details"]["unmapped_area_m2"]
    layers["class_map"]["9"] = "fallow_bare_soil"
    ok = estimate(api, env, watershed_ids=[env["basin"]["id"]],
                  rainfall={"mode": "event", "depth_mm": 80}, cn={"layers": layers})
    assert ok.status_code == 200, ok.text
    comps = ok.json()["units"][0]["components"]
    assert {c["land_use"] for c in comps} >= {"woods_good", "pasture_fair"}
    assert sum(c["fraction"] for c in comps) == pytest.approx(1, abs=1e-3)


def test_land_use_without_tr55_value_needs_override(api, env):
    comp = [{"land_use": "paddy", "hsg": "C", "fraction": 1}]
    r = estimate(api, env, watershed_ids=[env["basin"]["id"]],
                 rainfall={"mode": "event", "depth_mm": 80}, cn={"composition": comp})
    assert r.status_code == 422
    r2 = estimate(api, env, watershed_ids=[env["basin"]["id"]],
                  rainfall={"mode": "event", "depth_mm": 80},
                  cn={"composition": comp,
                      "overrides": {"paddy": {"C": 82, "source": "Synthetic test value"}}})
    assert r2.status_code == 200
    assert any("overrides" in w for w in r2.json()["warnings"])


def test_field_surveyor_cannot_estimate(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/runoff/estimate", headers=env["s"], json={
        "watershed_ids": [env["basin"]["id"]], "rainfall": {"mode": "event", "depth_mm": 50},
        "cn": {"composition": COMP}})
    assert r.status_code == 403


def test_cn_table(api, env):
    t = api.get(f"{A}/runoff/cn-table", headers=env["s"]).json()
    assert t["land_uses"]["woods_good"]["B"] == 55 and "TR-55" in t["source"]



