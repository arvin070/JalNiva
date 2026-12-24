"""M21 storage and recharge. DEM, designs, runoff and parcels are all SYNTHETIC."""

import numpy as np
import pytest
from geoalchemy2.shape import from_shape
from pyproj import Transformer
from shapely.geometry import MultiPolygon, Polygon

from app.models.auth import Role
from app.models.geo import LandParcel
from app.models.hydro import AnalysisResult
from app.water_storage import engine as ws
from tests.test_design import CHECK_DAM, f

A = "/api/v1"
X0, Y0, RES = 765000.0, 910000.0, 30.0


def ll(row, col):
    return Transformer.from_crs(32643, 4326, always_xy=True).transform(
        X0 + (col + 0.5) * RES, Y0 - (row + 0.5) * RES)


def box():
    z = np.full((9, 9), 10.0)
    z[2:7, 2:7] = 0.0  # 5 × 5 flat basin, walls 10 m
    return z, np.ones_like(z, bool), (4, 4)


def test_eav_and_depth_distribution_on_a_box():
    z, up, site = box()
    curve = ws.eav_curve(z, up, site, 0.0, 2.0, 100.0, steps=4)
    assert [r["volume_m3"] for r in curve] == [0.0, 1250.0, 2500.0, 3750.0, 5000.0]
    assert curve[-1]["area_m2"] == 2500.0
    lvl = ws.at_level(z, up, site, 1.0, 100.0)
    assert lvl["volume_m3"] == 2500.0 and lvl["max_depth_m"] == 1.0
    assert lvl["depth_distribution"][1] == {"depth_m": "0.5–1", "area_m2": 2500.0}
    # cells not upstream of the site are never flooded
    up2 = up.copy()
    up2[:, 5:] = False
    assert ws.at_level(z, up2, site, 1.0, 100.0)["area_m2"] == 1500.0


def test_water_balance_closes_and_spills():
    z, up, site = box()
    curve = ws.eav_curve(z, up, site, 0.0, 2.0, 100.0, steps=4)
    dim = {10: 31, 11: 30, 12: 31}
    nolos = ws.water_balance(curve, 5000.0, 0.0, {10: 3000, 11: 3000, 12: 3000}, None, None,
                             [10, 11, 12], dim)
    assert nolos["spill_m3"] == pytest.approx(4000, abs=1)
    assert nolos["end_storage_m3"] == pytest.approx(5000, abs=1)
    assert nolos["recharge_m3"] is None and nolos["evaporation_m3"] is None
    full = ws.water_balance(curve, 5000.0, 1250.0, {10: 3000, 11: 3000, 12: 3000},
                            {10: 4.0, 11: 4.0, 12: 4.0}, 20.0, [10, 11, 12], dim)
    assert abs(full["closure_error_m3"]) < 0.01
    assert full["recharge_m3"] > full["evaporation_m3"] > 0
    assert full["months"][-1]["end_usable_m3"] == pytest.approx(
        max(0.0, full["end_storage_m3"] - 1250.0), abs=0.2)


@pytest.fixture
def env(make, api, db, tmp_path):
    from app.ingest import synthetic
    org = make.org()
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    eng_user = make.user(org, Role.CIVIL_ENGINEER)
    pid = make.project(org, admin, code="KK-STOR")["id"]
    api.post(f"{A}/projects/{pid}/members", headers=admin,
             json={"user_id": str(eng_user.id), "role": "civil_engineer"})
    eng = make.login(eng_user)
    ds = api.post(f"{A}/datasets", headers=admin, json={
        "project_id": pid, "slug": "valley", "name": "valley", "kind": "dem",
        "source_name": "Synthetic fixture", "is_demo": True}).json()
    path = synthetic.valley_dem(tmp_path / "synthetic_v.tif")
    with open(path, "rb") as fh:
        dem = api.post(f"{A}/datasets/{ds['id']}/upload", headers=admin,
                       files={"file": (path.name, fh)}).json()["version"]
    flow = api.post(f"{A}/projects/{pid}/hydrology/flow", headers=admin,
                    json={"dem_version_id": dem["id"]}).json()
    dam = make.candidate(pid, "check_dam", *ll(100, 60), code="CD-0001")
    pond = make.candidate(pid, "farm_pond", *ll(30, 30), method="area", code="FP-0001")
    bare = make.candidate(pid, "check_dam", *ll(70, 60), code="CD-0002")

    def reviewed(cand, structure, inputs):
        d = api.post(f"{A}/projects/{pid}/designs", headers=eng, json={
            "structure_type": structure, "title": "synthetic", "inputs": inputs,
            "candidate_site_id": str(cand.id)}).json()
        assert api.post(f"{A}/projects/{pid}/designs/{d['id']}/submit",
                        headers=eng).status_code == 200, d
        api.post(f"{A}/projects/{pid}/designs/{d['id']}/review", headers=admin,
                 json={"decision": "concept_reviewed", "notes": "synthetic review"})
        return d["id"]

    reviewed(dam, "check_dam", CHECK_DAM)
    reviewed(pond, "farm_pond", {
        "ground_level_m": f(55, "m"), "ground_slope_percent": f(2, "%"),
        "soil_description": f("synthetic clay loam", source="lab_test"),
        "material_option": f("clay_lined", source="engineer_judgement"),
        "top_length_m": f(20, "m", "engineer_judgement"),
        "top_width_m": f(15, "m", "engineer_judgement"),
        "depth_m": f(3, "m", "engineer_judgement"),
        "side_slope_h_per_v": f(1.5, "h:v", "engineer_judgement")})
    run = AnalysisResult(project_id=pid, kind="runoff_seasonal", params={}, params_hash="s",
                         result={"rainfall": {"season": "ne_monsoon"}, "warnings": [],
                                 "aggregate": {"area_km2": 10.0, "runoff_mm": {
                                     "median": 60.0, "dry": 20.0, "heavy": 120.0,
                                     "dependable_75pct": 35.0}}})
    c0 = [ll(96, 54), ll(96, 66), ll(101, 66), ll(101, 54)]
    parcel = LandParcel(project_id=pid, survey_number="S-1 (synthetic)",
                        village="Synthetic Village", ownership_type="private",
                        geom=from_shape(MultiPolygon([Polygon(c0)]), srid=4326))
    db.add_all([run, parcel])
    db.commit()
    return {"pid": pid, "h": admin, "eng": eng, "flow": flow, "dam": dam, "pond": pond,
            "bare": bare,
            "runoff": str(run.id)}


def test_storage_estimate_end_to_end(api, env):
    pid, dam, pond = env["pid"], str(env["dam"].id), str(env["pond"].id)
    r = api.post(f"{A}/projects/{pid}/water-storage/estimate", headers=env["h"], json={
        "flow_job_id": env["flow"]["id"], "runoff_result_id": env["runoff"],
        "candidate_ids": [dam, pond, str(env["bare"].id)],
        "dem_vertical_error_m": {"value": 0.5, "source": "synthetic test value"},
        "evaporation_mm_day": {"monthly": {"10": 4.0, "11": 3.5, "12": 3.5},
                               "source": "synthetic test values"},
        "per_candidate": {dam: {"dead_storage_depth_m": {"value": 0.3,
                                                         "source": "synthetic sill"},
                                "percolation_mm_day": {"value": 10, "source": "synthetic"}}}})
    assert r.status_code == 200, r.text
    out = r.json()
    d = out["candidates"][dam]
    assert d["status"] == "estimated" and d["design"]["depth_above_bed_m"] == 1.5
    s = d["storage"]
    assert s["gross_m3"] > s["usable_m3"] > 0 and s["dead_m3"] > 0
    lo, hi = d["uncertainty"]["volume_m3"]
    assert lo < s["gross_m3"] < hi
    vols = [x["volume_m3"] for x in d["elevation_area_volume"]]
    assert vols == sorted(vols) and vols[0] == 0
    assert d["terrain"]["resolution_m"] == 30.0 and d["terrain"]["is_demo"]
    assert any("DEMONSTRATION" in x for x in d["limitations"])
    ar = d["available_runoff"]
    assert ar["volume_m3"]["heavy"] > ar["volume_m3"]["dry"] > 0
    wb = d["water_balance"]["scenarios"]
    assert wb["heavy"]["captured_m3"] >= wb["dry"]["captured_m3"]
    assert all(abs(b["closure_error_m3"]) < 0.1 for b in wb.values())
    rr = d["estimated_recharge"]["range_m3"]
    assert rr[0] <= rr[1] and rr[1] > 0
    parcels = d["affected_land"]["parcels"]
    assert parcels and parcels[0]["ownership_category"] == "private"
    assert parcels[0]["inundated_upper_m2"] >= parcels[0]["inundated_m2"] > 0
    p = out["candidates"][pond]
    assert p["storage"]["gross_m3"] == pytest.approx(508.5, abs=0.1)  # prismoidal, M20
    assert p["storage"]["usable_m3"] is None and "not determined" in p["storage"]["usable_basis"]
    assert p["estimated_recharge"]["range_m3"] is None  # no percolation rate supplied
    assert out["candidates"][str(env["bare"].id)]["status"] == "no_reviewed_design"
    one = api.get(f"{A}/projects/{pid}/water-storage/candidates/{dam}", headers=env["h"]).json()
    assert "inundation_geojson" not in one["affected_land"]
    gj = api.get(f"{A}/projects/{pid}/water-storage/candidates/{dam}/overlay.geojson",
                 headers=env["h"]).json()
    assert [x["properties"]["layer"] for x in gj["features"]] == [
        "upper_uncertainty_extent", "full_supply_inundation"]


def test_default_vertical_error_is_flagged(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/water-storage/estimate", headers=env["h"], json={
        "flow_job_id": env["flow"]["id"], "candidate_ids": [str(env["dam"].id)]}).json()
    assert any("assumed" in a for a in r["assumptions"])
    d = r["candidates"][str(env["dam"].id)]
    assert d["terrain"]["vertical_error_source"].startswith("ASSUMED")
    assert any("indicative only" in x for x in d["limitations"])  # ±2 m vs 1.5 m depth
    assert d["water_balance"] is None
