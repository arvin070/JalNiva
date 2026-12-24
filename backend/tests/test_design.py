"""M20 conceptual design workspace. All values are SYNTHETIC test inputs."""

import pytest

from app.design import engine as de
from app.models.auth import Role
from app.rules import engine

A = "/api/v1"
TPL = engine.builtin_versions("design_template")["2026.1"]


def f(value, unit=None, source="field_survey"):
    return {"value": value, "unit": unit, "source": source}


CHECK_DAM = {
    "bed_level_m": f(42.0, "m"), "stream_width_m": f(800, "cm"), "bank_height_m": f(2.5, "m"),
    "foundation_strata": f("weathered rock at 1.2 m", source="lab_test"),
    "foundation_depth_to_hard_strata_m": f(1.2, "m"),
    "material_option": f("masonry", source="engineer_judgement"),
    "crest_length_m": f(10, "m", "engineer_judgement"),
    "weir_height_m": f(1.5, "m", "engineer_judgement"),
    "crest_width_m": f(0.6, "m", "engineer_judgement"),
    "upstream_slope_h_per_v": f(0, "h:v", "engineer_judgement"),
    "downstream_slope_h_per_v": f(0.5, "h:v", "engineer_judgement"),
    "upstream_sections": f([{"chainage_m": 0, "area_m2": 12}, {"chainage_m": 50, "area_m2": 8},
                            {"chainage_m": 100, "area_m2": 0}]),
}


def test_templates_valid_and_units():
    assert de.validate_templates(TPL) == []
    t = TPL["templates"]["check_dam"]
    ok, errs = de.normalise(t, {"stream_width_m": f(800, "cm"), "bank_height_m": f(3, "ft")})
    assert errs == [] and ok["stream_width_m"]["value"] == 8.0
    assert ok["bank_height_m"]["value"] == pytest.approx(0.9144)
    _, errs = de.normalise(t, {"stream_width_m": f(8, "m2"),
                               "weir_height_m": f(150, "m", "engineer_judgement"),
                               "crest_length_m": f(5, "m", "a guess"),
                               "nonsense": f(1, "m")})
    joined = " ".join(errs)
    assert "not a length unit" in joined and "outside the plausible range" in joined
    assert "source must be" in joined and "not a field" in joined


def test_geometry_and_engineering_gate():
    t = TPL["templates"]["check_dam"]
    inputs, _ = de.normalise(t, {**CHECK_DAM, "weir_coefficient": f(1.7, "-",
                                                                     "engineer_judgement"),
                                 "head_over_crest_m": f(0.5, "m", "engineer_judgement")})
    out, errs = de.calculate("check_dam", t, inputs, template_approved=False)
    assert errs == []
    assert out["base_width_m"]["value"] == pytest.approx(0.6 + 0.5 * 1.5)
    assert out["section_area_m2"]["value"] == pytest.approx((0.6 + 1.35) / 2 * 1.5)
    assert out["body_volume_m3"]["value"] == pytest.approx(out["section_area_m2"]["value"] * 10)
    assert out["storage_m3"]["value"] == pytest.approx(500 + 200)  # average end area
    assert out["weir_discharge_m3s"]["status"] == "not_run"  # unapproved template
    out2, _ = de.calculate("check_dam", t, inputs, template_approved=True)
    assert out2["weir_discharge_m3s"]["value"] == pytest.approx(1.7 * 10 * 0.5 ** 1.5, abs=1e-3)
    pond = TPL["templates"]["farm_pond"]
    p, _ = de.normalise(pond, {"top_length_m": f(20, "m"), "top_width_m": f(15, "m"),
                               "depth_m": f(3, "m"), "side_slope_h_per_v": f(1.5, "h:v")})
    po, _ = de.calculate("farm_pond", pond, p, False)
    # bottom 11 × 6, mid 15.5 × 10.5 → 3/6 × (300 + 4·162.75 + 66)
    assert po["volume_m3"]["value"] == pytest.approx(0.5 * (300 + 651 + 66))
    bad, _ = de.normalise(pond, {"top_length_m": f(5, "m"), "top_width_m": f(5, "m"),
                                 "depth_m": f(3, "m"), "side_slope_h_per_v": f(2, "h:v")})
    _, errs = de.calculate("farm_pond", pond, bad, False)
    assert "no pond bottom" in errs[0]


@pytest.fixture
def ws(make, api):
    org = make.org()
    author = make.user(org, Role.CIVIL_ENGINEER)
    h = make.login(author)
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, admin, code="KK-DES")["id"]
    for u in (author,):
        api.post(f"{A}/projects/{pid}/members", headers=admin,
                 json={"user_id": str(u.id), "role": "civil_engineer"})
    return {"pid": pid, "h": h, "admin": admin}


def test_design_workflow(api, ws):
    pid, h, admin = ws["pid"], ws["h"], ws["admin"]
    partial = {k: v for k, v in CHECK_DAM.items() if k != "foundation_strata"}
    r = api.post(f"{A}/projects/{pid}/designs", headers=h, json={
        "structure_type": "check_dam", "title": "CD axis 1 masonry", "inputs": partial})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["completeness"]["missing_required"] == ["foundation_strata"]
    assert d["template_status"] == "provisional_default" and "NOT FOR CONSTRUCTION" in d["notice"]
    did = d["id"]
    svg = api.get(f"{A}/projects/{pid}/designs/{did}/drawing.svg", headers=h)
    assert svg.status_code == 200 and "NOT FOR CONSTRUCTION" in svg.text
    assert api.post(f"{A}/projects/{pid}/designs/{did}/submit", headers=h).status_code == 422
    # inconsistent: weir higher than the banks → error recorded, no drawing
    u = api.put(f"{A}/projects/{pid}/designs/{did}/inputs", headers=h, json={
        "inputs": {"foundation_strata": CHECK_DAM["foundation_strata"],
                   "weir_height_m": f(3, "m", "engineer_judgement")},
        "change_note": "add strata; raise weir"}).json()
    assert u["revision"] == 2 and u["consistency_errors"] and not u["has_drawing"]
    assert api.post(f"{A}/projects/{pid}/designs/{did}/submit", headers=h).status_code == 422
    u = api.put(f"{A}/projects/{pid}/designs/{did}/inputs", headers=h, json={
        "inputs": {"weir_height_m": f(1.5, "m", "engineer_judgement")},
        "change_note": "restore weir height"}).json()
    assert u["completeness"]["ready_for_review"] and not u["consistency_errors"]
    revs = api.get(f"{A}/projects/{pid}/designs/{did}/revisions", headers=h).json()
    assert [x["revision"] for x in revs] == [1, 2, 3]
    assert revs[1]["changed_fields"] == ["foundation_strata", "weir_height_m"]
    assert api.post(f"{A}/projects/{pid}/designs/{did}/submit", headers=h).status_code == 200
    assert api.put(f"{A}/projects/{pid}/designs/{did}/inputs", headers=h, json={
        "inputs": {}, "change_note": "edit after submit"}).status_code == 422
    # author cannot review; engineers without design:review are refused
    rv = {"decision": "concept_reviewed", "notes": "Concept geometry checked"}
    assert api.post(f"{A}/projects/{pid}/designs/{did}/review", headers=h,
                    json=rv).status_code == 403
    ok = api.post(f"{A}/projects/{pid}/designs/{did}/review", headers=admin, json=rv)
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "concept_reviewed"
    assert "not a construction approval" in ok.json()["review_meaning"].lower()
    # alternative design in the same group
    alt = api.post(f"{A}/projects/{pid}/designs", headers=h, json={
        "structure_type": "check_dam", "title": "CD axis 1 gabion", "alternative_of": did,
        "inputs": {**CHECK_DAM, "material_option": f("gabion", source="engineer_judgement"),
                   "downstream_slope_h_per_v": f(1, "h:v", "engineer_judgement")}}).json()
    cmp = api.get(f"{A}/projects/{pid}/designs/{did}/alternatives", headers=h).json()
    assert len(cmp["alternatives"]) == 2 and alt["alternative_group"] == cmp["alternative_group"]
    assert cmp["inputs_that_differ"] == ["downstream_slope_h_per_v", "material_option"]
    # agent
    ag = api.post(f"{A}/projects/{pid}/agents/engineering-design", headers=h, json={
        "tool": "compare_alternatives", "arguments": {"design_id": did}}).json()
    assert {a["material"] for a in ag["answer"]} == {"masonry", "gabion"}
    assert any("certify" in g for g in api.get(f"{A}/projects/{pid}/agents/engineering-design",
                                               headers=h).json()["guardrails"])


def test_gis_estimates_block_review(api, ws):
    inputs = {**CHECK_DAM, "stream_width_m": f(8, "m", "gis_estimate")}
    d = api.post(f"{A}/projects/{ws['pid']}/designs", headers=ws["h"], json={
        "structure_type": "check_dam", "title": "desk estimate", "inputs": inputs}).json()
    assert d["completeness"]["unverified_field_inputs"] == ["stream_width_m"]
    r = api.post(f"{A}/projects/{ws['pid']}/designs/{d['id']}/submit", headers=ws["h"])
    assert r.status_code == 422 and "gis_estimate" in r.text
