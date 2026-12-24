"""M25 preliminary BOQ. Designs and coefficients are SYNTHETIC test values."""

import io

import pytest

from app.boq import engine as be
from app.boq import service as svc
from app.core.exceptions import ValidationAppError
from app.design import engine as de
from app.rules import engine
from tests.test_design import CHECK_DAM, f
from tests.test_water_storage import env  # noqa: F401

A = "/api/v1"
TPL = engine.builtin_versions("boq_template")["2026.1"]
DT = engine.builtin_versions("design_template")["2026.1"]["templates"]["check_dam"]
SYN = "synthetic test value"
PARAMS = {k: {"value": v, "source": SYN} for k, v in {
    "working_space_m": 1.0, "bulking_factor": 1.25, "disposal_lead_km": 2.0,
    "material_lead_km": 10.0, "material_density_t_per_m3": 2.3, "cement_bags_per_m3": 1.5,
    "sand_m3_per_m3": 0.3, "stone_m3_per_m3": 1.1, "labour_days_per_m3_body": 1.2,
    "labour_days_per_m3_excavation": 0.5, "excavator_output_m3_per_h": 20.0}.items()}


def rows(params):
    inputs, _ = de.normalise(DT, CHECK_DAM)
    derived, _ = de.calculate("check_dam", DT, inputs, False)
    env_, src = be.design_env(inputs, derived)
    return {r["code"]: r for r in be.compute(TPL["templates"]["check_dam"], env_, src, params,
                                             inputs, derived)}


def test_template_valid_and_formulas_safe():
    assert be.validate_template(TPL) == []
    with pytest.raises(ValidationAppError):
        be.evaluate("().__class__", {})
    bad = {**TPL, "templates": {"x": [{"code": "A", "category": "excavation",
                                       "description": "d", "unit": "m3",
                                       "formula": "open('f')"}]}}
    assert any("Only sqrt" in e for e in be.validate_template(bad))


def test_quantities_from_reviewed_geometry_and_sourced_parameters():
    r = rows(PARAMS)
    base_w, length, depth = 0.6 + 0.5 * 1.5, 10.0, 1.2
    assert r["EX-1"]["quantity"] == pytest.approx((base_w + 2) * length * depth, abs=1e-3)
    assert r["MT-1"]["quantity"] == pytest.approx((0.6 + base_w) / 2 * 1.5 * 10, abs=1e-3)
    assert r["MT-1"]["description"] == "Structure body (masonry)"
    assert r["MT-2"]["quantity"] == pytest.approx(r["MT-1"]["quantity"] * 1.5, abs=1e-3)
    assert r["EX-1"]["inputs_used"]["working_space_m"]["source"] == f"parameter ({SYN})"
    assert r["EX-1"]["inputs_used"]["crest_length_m"]["source"].startswith("design input")
    assert r["EM-2"]["status"] == "manual_required"
    assert any("not from survey" in x for x in r["MT-1"]["flags"])  # engineer judgement


def test_missing_parameters_are_flagged_not_assumed():
    r = rows({"working_space_m": PARAMS["working_space_m"]})
    assert r["SP-1"]["status"] == "computed"
    assert r["MT-2"]["status"] == "missing_input"
    assert r["MT-2"]["missing"] == ["cement_bags_per_m3"] and r["MT-2"]["quantity"] is None
    assert r["TR-1"]["missing"] == ["bulking_factor", "disposal_lead_km"]


def _view(r):
    items = [{**x, "rate": None, "amount": None, "source": "template", "override": None,
              "notes": None, "computed_quantity": x["quantity"], "verified": False}
             for x in r.values()]
    return {"title": "Synthetic BOQ", "revision": 1, "design_revision": 1, "status": "draft",
            "stale": False, "template_version": "2026.1", "template_status": "provisional",
            "notice": TPL["notice"], "items": items, "parameters": PARAMS,
            "summary": {"missing_parameters": ["x"]}}


def test_exports_csv_xlsx_pdf():
    v = _view(rows(PARAMS))
    csv = svc.to_csv(v).decode()
    assert "PRELIMINARY QUANTITIES" in csv and "EX-1" in csv
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(svc.to_xlsx(v)))
    assert wb.sheetnames == ["BOQ", "Inputs", "Parameters"]
    assert wb["BOQ"]["A5"].value == "SP-1"
    pdf = svc.to_pdf(v)
    assert pdf[:5] == b"%PDF-"


def test_boq_api_workflow(api, env):  # noqa: F811
    pid, h = env["pid"], env["h"]
    designs = api.get(f"{A}/projects/{pid}/designs", headers=h,
                      params={"candidate_id": str(env["dam"].id)}).json()
    did = designs[0]["id"]
    r = api.post(f"{A}/projects/{pid}/boq", headers=h, json={
        "design_id": did, "parameters": {"working_space_m": {"value": 1, "source": SYN}}})
    assert r.status_code == 201, r.text
    b = r.json()
    assert "cement_bags_per_m3" in b["summary"]["missing_parameters"]
    assert b["summary"]["unverified"] and not b["stale"]
    bid = b["id"]
    bad = api.post(f"{A}/projects/{pid}/boq", headers=h, json={
        "design_id": did, "parameters": {"made_up": {"value": 1, "source": SYN}}})
    assert bad.status_code == 422
    b = api.put(f"{A}/projects/{pid}/boq/{bid}/parameters", headers=h,
                json={"parameters": PARAMS}).json()
    assert b["revision"] == 2 and not b["summary"]["missing_parameters"]
    b = api.put(f"{A}/projects/{pid}/boq/{bid}/items/EM-2", headers=h, json={
        "quantity": 1, "reason": "one lump-sum item (synthetic)"}).json()
    em2 = next(i for i in b["items"] if i["code"] == "EM-2")
    assert em2["status"] == "manual" and em2["flags"] == []
    b = api.put(f"{A}/projects/{pid}/boq/{bid}/items/MT-4", headers=h, json={
        "quantity": 20, "reason": "synthetic override for test"}).json()
    mt4 = next(i for i in b["items"] if i["code"] == "MT-4")
    assert mt4["status"] == "manual_override" and mt4["computed_quantity"] != 20
    assert api.post(f"{A}/projects/{pid}/boq/{bid}/submit", headers=h).status_code == 200
    rv = api.post(f"{A}/projects/{pid}/boq/{bid}/review", headers=h,
                  json={"decision": "reviewed", "notes": "self review"})
    assert rv.status_code == 403  # the author cannot review
    for fmt, magic in (("csv", b'"# PRELIMINARY'), ("xlsx", b"PK"), ("pdf", b"%PDF")):
        x = api.get(f"{A}/projects/{pid}/boq/{bid}/export.{fmt}", headers=h)
        assert x.status_code == 200 and x.content.startswith(magic)
    # a design change makes the BOQ stale until the design is reviewed again
    eng = env["eng"]
    api.put(f"{A}/projects/{pid}/designs/{did}/inputs", headers=eng, json={
        "inputs": {"crest_length_m": f(12, "m", "engineer_judgement")},
        "change_note": "longer crest"})
    assert api.get(f"{A}/projects/{pid}/boq/{bid}", headers=h).json()["stale"]
    assert api.post(f"{A}/projects/{pid}/designs/{did}/submit",
                    headers=eng).status_code == 200
    rv = api.post(f"{A}/projects/{pid}/designs/{did}/review", headers=h, json={
        "decision": "concept_reviewed", "notes": "longer crest accepted (synthetic)"}).json()
    assert rv["boq_recalculated"] == [bid]
    b = api.get(f"{A}/projects/{pid}/boq/{bid}", headers=h).json()
    assert not b["stale"] and b["status"] == "draft"
    assert "MT-1" in b["history"][-1]["changed"]  # body volume follows the new crest
    mt4 = next(i for i in b["items"] if i["code"] == "MT-4")
    assert mt4["status"] == "manual_override" and any("re-check" in x for x in mt4["flags"])
