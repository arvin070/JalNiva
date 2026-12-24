"""M22 hydrological scenarios. All networks, runoff and imports are SYNTHETIC."""

import numpy as np
import pytest

from app.models.hydro import AnalysisResult
from app.scenarios import charts
from app.scenarios import engine as se
from tests.test_water_storage import env  # noqa: F401  (shared synthetic fixture)

A = "/api/v1"


def curve(gross, area):
    return [{"volume_m3": 0.0, "area_m2": 0.0}, {"volume_m3": gross, "area_m2": area}]


def test_scenario_depths_and_future_sensitivity():
    d = se.scenario_depths({"median": 60, "dry": 20, "normal": 60, "heavy": 120,
                            "dependable_75pct": 35},
                           [{"rainfall_change_pct": -20, "runoff_elasticity": 1.5}])
    assert d["baseline"]["runoff_mm"] == 35 and d["heavy"]["runoff_mm"] == 120
    assert d["future_-20pct"]["runoff_mm"] == pytest.approx(60 * 0.7)
    assert "not a climate projection" in d["future_-20pct"]["basis"]
    w, basis = se.daily_pattern(4, [0, 10, 2.5, 5.0])
    assert w.sum() == pytest.approx(1) and w[0] == 0 and w[1] > w[3]
    assert "representative year" in basis


def test_cascade_conserves_mass_and_reports_overflow():
    nodes = {"up": {"downstream": "down", "curve": curve(1000, 500), "gross_m3": 1000,
                    "dead_m3": 0, "perc_mm_day": 10, "capacity_m3s": 0.001},
             "down": {"downstream": None, "curve": curve(2000, 800), "gross_m3": 2000,
                      "dead_m3": 0, "perc_mm_day": None, "capacity_m3s": None}}
    local = {"up": np.full(30, 200.0), "down": np.full(30, 50.0)}
    after = se.network_balance(nodes, ["up", "down"], local, np.full(30, 5.0), True)
    before = se.network_balance(nodes, ["up", "down"], local, None, False)
    mb = after["mass_balance"]
    assert abs(mb["error_m3"]) < 1e-6 and mb["max_daily_node_error_m3"] < 1e-6
    assert before["nodes"]["down"]["outflow_m3"] == pytest.approx(7500)
    assert after["nodes"]["down"]["outflow_m3"] < 7500
    up = after["nodes"]["up"]
    assert up["spill_days"] > 0 and up["recharge_m3"] > 0
    assert after["nodes"]["down"]["upstream_inflow_m3"] == pytest.approx(up["outflow_m3"])
    assert any("weir capacity" in x for x in up["overflow_indicators"])
    assert any("cascade" in x for x in after["nodes"]["down"]["overflow_indicators"])
    svg = charts.availability_bars("t", [("dry", 100, 50), ("heavy", 900, 700)])
    assert "not a flood forecast" in svg and "before works" in svg


def test_scenario_run_api(api, env, db):  # noqa: F811
    pid = env["pid"]
    dam = str(env["dam"].id)
    est = api.post(f"{A}/projects/{pid}/water-storage/estimate", headers=env["h"], json={
        "flow_job_id": env["flow"]["id"], "runoff_result_id": env["runoff"],
        "candidate_ids": [dam, str(env["pond"].id)],
        "dem_vertical_error_m": {"value": 0.5, "source": "synthetic"},
        "per_candidate": {dam: {"percolation_mm_day": {"value": 10,
                                                       "source": "synthetic"}}}}).json()
    r = api.post(f"{A}/projects/{pid}/scenarios/run", headers=env["h"], json={
        "water_storage_result_id": est["id"], "runoff_result_id": env["runoff"],
        "future": [{"rainfall_change_pct": 15}]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert set(out["scenarios"]) == {"baseline", "dry", "normal", "heavy", "future_+15pct"}
    for sc in out["scenarios"].values():
        assert abs(sc["mass_balance"]["error_m3"]) < 0.01
        assert sc["network_outflow_m3"]["after"] <= sc["network_outflow_m3"]["before"]
    assert "not a validated flood forecast" in out["notice"]
    assert any("evaporation" in w.lower() for w in out["warnings"])
    cmp = api.get(f"{A}/projects/{pid}/scenarios/{out['id']}/compare", headers=env["h"]).json()
    dry = next(x for x in cmp["rows"] if x["scenario"] == "dry")
    heavy = next(x for x in cmp["rows"] if x["scenario"] == "heavy")
    assert heavy["outflow_before_m3"] > dry["outflow_before_m3"]
    gj = api.get(f"{A}/projects/{pid}/scenarios/{out['id']}/map.geojson", headers=env["h"])
    layers = {f["properties"]["layer"] for f in gj.json()["features"]}
    assert layers == {"incremental_catchment", "structure"}
    svg = api.get(f"{A}/projects/{pid}/scenarios/{out['id']}/charts/storage.svg",
                  headers=env["h"], params={"scenario": "heavy"})
    assert svg.status_code == 200 and "CD-0001" in svg.text
    # specialist import with provenance; reviewed by someone else only
    imp = api.post(f"{A}/projects/{pid}/hydraulic-imports", headers=env["h"], json={
        "software": "HEC-RAS (synthetic)", "modeller": "Synthetic consultancy",
        "scenario_name": "100-year (synthetic)", "result_type": "water_level_timeseries",
        "validation_statement": "Synthetic test data; no calibration performed",
        "candidate_site_id": dam, "unit": "m",
        "timeseries_csv": "time,value\n2026-10-01T00:00,1.0\n2026-10-01T01:00,2.4\n"})
    assert imp.status_code == 201, imp.text
    assert imp.json()["data"]["peak"] == 2.4 and "not produced" in imp.json()["label"]
    rv = api.post(f"{A}/projects/{pid}/hydraulic-imports/{imp.json()['id']}/review",
                  headers=env["h"], json={"decision": "reviewed", "notes": "self review"})
    assert rv.status_code == 403
    db.query(AnalysisResult)  # session still usable
