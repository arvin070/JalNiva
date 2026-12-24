"""M12 rule engine and rule-set review workflow. Candidates are SYNTHETIC."""

import copy
import json
from pathlib import Path

import pytest

from app.models.auth import Role
from app.rules import engine

A = "/api/v1"
RULES = engine.builtin_versions("structure_recommendation")["2026.1"]

STREAM = {"on_stream": True, "stream_order": 2, "channel_slope_pct": 3.0,
          "upstream_area_km2": 4.0, "runoff_mm": 40, "infiltration_index": 0.7,
          "recharge_index": 0.7, "gw_depth_m": 6.0, "land_status": "government"}


def alt(res, name):
    return next(a for a in res["alternatives"] if a["structure"] == name)


def test_builtin_rules_are_valid_and_provisional():
    assert engine.validate_structure_rules(RULES) == []
    assert RULES["status"] == "provisional_default"
    assert set(RULES["structures"]) == {"check_dam", "farm_pond", "percolation_tank",
                                        "recharge_pit", "recharge_trench", "contour_bund"}


def test_stream_site_outcomes_and_explanations():
    res = engine.evaluate(RULES, STREAM, {"recharge": 1.0})
    assert alt(res, "check_dam")["status"] == "suitable"
    assert alt(res, "percolation_tank")["status"] == "suitable"
    fp = alt(res, "farm_pond")
    assert fp["status"] == "not_suitable"
    assert fp["rejection_explanations"][0]["id"] == "FP-1" and fp["rejection_explanations"][0][
        "observed"] is True
    # Objective "recharge" ranks the percolation tank above the check dam.
    order = [a["structure"] for a in res["alternatives"]]
    assert order.index("percolation_tank") < order.index("check_dam")
    assert "Not an approved design" in res["banner"]


def test_missing_parameters_give_insufficient_data_not_suitable():
    res = engine.evaluate(RULES, {"on_stream": True, "stream_order": 2})
    cd = alt(res, "check_dam")
    assert cd["status"] == "insufficient_data"
    assert {m["param"] for m in cd["missing_parameters"]} >= {"channel_slope_pct", "land_status"}
    rp = alt(res, "recharge_pit")
    assert rp["status"] == "insufficient_data"
    assert rp["missing_parameters"][0]["param"] == "gw_depth_m"


def test_preferred_failures_make_conditional():
    p = {**STREAM, "upstream_area_km2": 40}
    cd = alt(engine.evaluate(RULES, p), "check_dam")
    assert cd["status"] == "conditionally_suitable"
    assert cd["preferred_conditions_not_met"][0]["id"] == "CD-4"


def test_disputed_land_rejects_and_area_site_gets_bunds():
    assert alt(engine.evaluate(RULES, {**STREAM, "land_status": "disputed"}),
               "check_dam")["status"] == "not_suitable"
    area = {"on_stream": False, "terrain_slope_pct": 4.0, "landuse": "agriculture",
            "soil_hsg": "B", "infiltration_index": 0.3, "gw_depth_m": 1.5,
            "land_status": "private"}
    res = engine.evaluate(RULES, area, {"erosion_control": 1.0})
    assert alt(res, "contour_bund")["status"] == "suitable"
    assert alt(res, "farm_pond")["status"] == "suitable"
    assert alt(res, "recharge_pit")["status"] == "not_suitable"  # water table too shallow
    assert res["alternatives"][0]["structure"] == "contour_bund"


def test_schema_validation_catches_errors():
    bad = copy.deepcopy(RULES)
    bad["structures"]["check_dam"]["conditions"][0]["op"] = "~"
    bad["structures"]["farm_pond"]["conditions"][0]["param"] = "nonsense"
    errs = engine.validate_structure_rules(bad)
    assert any("operator" in e for e in errs) and any("unknown parameter" in e for e in errs)


# ---- API -------------------------------------------------------------------------------


@pytest.fixture
def env(make, api):
    org = make.org()
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, admin, code="KK-REC")["id"]
    eng1, eng2 = make.user(org, Role.CIVIL_ENGINEER), make.user(org, Role.CIVIL_ENGINEER)
    analyst = make.user(org, Role.GIS_ANALYST)
    for u, r in ((eng1, "civil_engineer"), (eng2, "civil_engineer"), (analyst, "gis_analyst")):
        api.post(f"{A}/projects/{pid}/members", headers=admin,
                 json={"user_id": str(u.id), "role": r})
    c1 = make.candidate(pid, "check_dam", 77.41, 8.19, evidence={
        "stream_order": 2, "channel_slope_pct": 3.0, "upstream_area_km2": 4.0,
        "runoff_mm": 40.0, "infiltration": 0.7, "recharge": 0.7, "gw_depth": 6.0})
    c2 = make.candidate(pid, "farm_pond", 77.42, 8.18, method="area", evidence={
        "distance_to_stream_m": 400, "terrain_slope_pct": 2.0, "landuse": "agriculture",
        "infiltration": 0.3})
    return {"pid": pid, "admin": admin, "e1": make.login(eng1), "e2": make.login(eng2),
            "an": make.login(analyst), "c1": c1, "c2": c2}


def test_recommendation_endpoint(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/recommendations", headers=env["e1"], json={
        "candidate_ids": [str(env["c1"].id), str(env["c2"].id)],
        "objectives": {"storage": 1.0},
        "site_parameters": {str(env["c1"].id): {"land_status": "government",
                                                "_source": "Synthetic field note"}}})
    assert r.status_code == 200, r.text
    out = r.json()
    c1 = out["candidates"][str(env["c1"].id)]
    assert "check_dam" in c1["suitable_alternatives"]
    assert c1["parameter_sources"]["land_status"].startswith("engineer-supplied")
    c2 = out["candidates"][str(env["c2"].id)]
    fp = next(a for a in c2["alternatives"] if a["structure"] == "farm_pond")
    assert fp["status"] == "conditionally_suitable"  # land status unknown (preferred)
    assert out["rule_set"]["status"] == "provisional_default"
    assert any("not engineer-approved" in w for w in out["warnings"])
    assert api.get(f"{A}/projects/{env['pid']}/recommendations/{out['id']}",
                   headers=env["an"]).json()["banner"] == engine.BANNER


def test_overrides_need_a_source(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/recommendations", headers=env["e1"], json={
        "candidate_ids": [str(env["c1"].id)],
        "site_parameters": {str(env["c1"].id): {"land_status": "government"}}})
    assert r.status_code == 422


def test_rule_set_review_workflow(api, env, settings):
    content = copy.deepcopy(RULES)
    content["structures"]["check_dam"]["conditions"][1]["value"] = [1, 2]
    body = {"version": "2027.1-test", "content": content, "based_on_version": "2026.1",
            "change_notes": "Limit check dams to orders 1–2 (synthetic test)"}
    assert api.post(f"{A}/rule-sets", headers=env["an"], json=body).status_code == 403
    draft = api.post(f"{A}/rule-sets", headers=env["e1"], json=body).json()
    assert draft["status"] == "draft"
    rid = draft["id"]
    assert api.post(f"{A}/rule-sets/{rid}/submit", headers=env["e1"]).json()["status"] == \
        "in_review"
    own = api.post(f"{A}/rule-sets/{rid}/review", headers=env["e1"],
                   json={"decision": "approve", "notes": "looks fine"})
    assert own.status_code == 403  # two-person rule
    ok = api.post(f"{A}/rule-sets/{rid}/review", headers=env["e2"],
                  json={"decision": "approve", "notes": "Checked against the brief"}).json()
    assert ok["status"] == "approved" and ok["file_uri"].endswith("2027.1-test.json")
    exported = json.loads((Path(settings.storage_dir) / ok["file_uri"]).read_text())
    assert exported["status"] == "approved"
    listing = api.get(f"{A}/rule-sets", headers=env["an"]).json()
    assert listing["active_default"]["version"] == "2027.1-test"
    # Order-3 stream site is now rejected under the approved version.
    r = api.post(f"{A}/projects/{env['pid']}/recommendations", headers=env["e1"], json={
        "candidate_ids": [str(env["c1"].id)],
        "site_parameters": {str(env["c1"].id): {"stream_order": 3, "land_status": "government",
                                                "_source": "synthetic"}}}).json()
    cd = next(a for a in r["candidates"][str(env["c1"].id)]["alternatives"]
              if a["structure"] == "check_dam")
    assert cd["status"] == "not_suitable" and r["warnings"] == []


def test_invalid_rule_set_is_refused(api, env):
    bad = copy.deepcopy(RULES)
    bad["structures"]["check_dam"]["conditions"][0].pop("reason")
    r = api.post(f"{A}/rule-sets", headers=env["e1"], json={"version": "bad-1", "content": bad})
    assert r.status_code == 422 and "reason is required" in json.dumps(r.json())
