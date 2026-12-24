"""M26 cost estimation. Every rate, factor and percentage here is a SYNTHETIC test value;
none is a real government rate or quotation."""

import json as _json
from datetime import date

import pytest
from sqlalchemy import select

from app.costing import charts
from app.costing import engine as ce
from app.costing import service as svc
from app.models.auth import AuditLog, Organization, Role
from app.models.project import Project
from tests.test_boq import PARAMS, SYN
from tests.test_water_storage import env  # noqa: F401

A = "/api/v1"


def rate(code, unit, per, **kw):
    return {"code": code, "unit": unit, "per_unit": per, "flags": [], "includes": [], **kw}


def test_units_normalise_and_effective_dates():
    assert ce.norm_unit("Cum") == ce.norm_unit("m³") == "m3"
    assert ce.norm_unit("Sq.m") == "m2" and ce.norm_unit("Nos") == "item"
    assert ce.adjusted(1000, 10, [1.1]) == pytest.approx(110)  # per 10 units, +10 %
    assert ce.effective_on(date(2026, 1, 1), None, date(2026, 6, 1))
    assert not ce.effective_on(date(2026, 1, 1), date(2026, 3, 31), date(2026, 6, 1))


def test_price_line_scenarios_mismatch_and_unpriced():
    line = {"code": "EX-1", "description": "d", "unit": "m3", "quantity": 100.0,
            "cost_category": "civil_works"}
    r = ce.price_line(line, [rate("A", "cum", 10.0), rate("Q", "m3", 12.0),
                             rate("B", "m2", 1.0)], 10)
    assert r["status"] == "priced"
    assert r["amount"] == {"low": 900.0, "expected": 1000.0, "high": 1320.0}
    assert any("'m2'" in f for f in r["flags"])  # the m2 rate is not used
    assert ce.price_line(line, [rate("B", "m2", 1.0)], None)["status"] == "unit_mismatch"
    assert ce.price_line(line, [], None)["status"] == "unpriced"
    assert ce.price_line({**line, "quantity": None}, [rate("A", "m3", 1)],
                         None)["status"] == "no_quantity"
    single = ce.price_line(line, [rate("A", "m3", 10.0)], None)
    assert single["amount"]["low"] == single["amount"]["high"] == 1000.0
    assert "quantity range not supplied" in single["flags"]


def _lines():
    mk = ce.price_line
    return [mk({"code": "MT-1", "description": "", "unit": "m3", "quantity": 10.0,
                "cost_category": "materials"},
               [rate("R1", "m3", 100.0, includes=["labour"])], None),
            mk({"code": "LB-1", "description": "", "unit": "person-days", "quantity": 5.0,
                "cost_category": "labour"}, [rate("R2", "day", 20.0)], None),
            mk({"code": "EM-2", "description": "", "unit": "item", "quantity": None,
                "cost_category": "mitigation"}, [], None)]


def test_summary_contingency_land_and_double_counting():
    land = [ce.price_line({"code": "LD-1", "description": "", "unit": "m2", "quantity": 50.0,
                           "cost_category": "land"}, [rate("L", "m2", 2.0)], None)]
    p = {"contingency_pct": {"value": 10, "source": SYN}}
    s = ce.summarise(_lines(), land, p)
    assert s["direct_works"]["expected"] == 1100.0
    assert s["contingency"]["expected"] == 110.0  # on works only
    assert s["land"]["expected"] == 100.0 and s["capital"]["expected"] == 1310.0
    assert s["completeness"] == {"lines": 4, "priced": 3, "unpriced_codes": ["EM-2"]}
    assert s["double_counting"] and "MT-1" in s["double_counting"][0]
    assert s["lifecycle"]["status"] == "missing_input"
    s0 = ce.summarise(_lines(), [], {})
    assert s0["contingency"]["expected"] == 0 and "contingency not included" in s0["flags"][0]


def test_lifecycle_present_value_closed_form():
    p = {k: {"value": v, "source": SYN} for k, v in {
        "design_life_years": 10, "discount_rate_pct": 5, "maintenance_pct_of_capital": 2,
        "contingency_pct": 0}.items()}
    p["periodic_costs"] = {"value": [{"description": "desilting", "every_years": 5,
                                      "amount": 100.0}], "source": SYN}
    s = ce.summarise(_lines()[:2], [], p)
    lc = s["lifecycle"]["scenarios"]["expected"]
    cap, annual = 1100.0, 22.0
    pv = cap + sum(annual / 1.05 ** t for t in range(1, 11)) + 100 / 1.05 ** 5 + \
        100 / 1.05 ** 10
    assert lc["present_value"] == pytest.approx(pv, abs=0.01)
    assert lc["undiscounted_total"] == pytest.approx(cap + 220 + 200)
    assert len(s["lifecycle"]["series"]["expected"]) == 11
    assert s["lifecycle"]["series"]["expected"][-1] == pytest.approx(pv, abs=0.05)


def test_parameter_and_item_validation():
    with pytest.raises(Exception, match="needs value and source"):
        svc.check_parameters({"contingency_pct": {"value": 5}})
    with pytest.raises(Exception, match="Unknown cost parameter"):
        svc.check_parameters({"made_up": {"value": 1, "source": SYN}})
    with pytest.raises(Exception, match="source_ref"):
        svc.check_items([{"code": "1", "category": "labour", "unit": "day", "rate": 1}])
    with pytest.raises(Exception, match="category"):
        svc.check_items([{"code": "1", "category": "x", "unit": "day", "rate": 1,
                          "source_ref": "p1"}])


def test_demo_file_is_labelled():
    import json
    d = json.loads(svc.DEMO_FILE.read_text())
    assert "DEMONSTRATION" in d["notice"] and "NOT current government rates" in d["notice"]
    assert all(i["code"].startswith("DEMO-") and i["description"].startswith("DEMONSTRATION")
               for i in d["items"])


def test_charts_render():
    p = {k: {"value": v, "source": SYN} for k, v in {
        "design_life_years": 5, "discount_rate_pct": 4, "maintenance_pct_of_capital": 1,
        "contingency_pct": 5}.items()}
    s = {**ce.summarise(_lines(), [], p), "label": svc.DEMO_LABEL, "currency": "INR"}
    b = charts.breakdown(s, "t")
    assert b.startswith("<svg") and "Materials" in b and "Contingency" in b
    assert "DEMONSTRATION" in b
    lc = charts.lifecycle(s, "t")
    assert "<polyline" in lc and "<polygon" in lc
    assert "not computed" in charts.lifecycle({**s, "lifecycle": {"status": "missing_input",
                                                                  "missing": ["x"]}}, "t")


# ---------------------------------------------------------------- API ------------------

DEMO_MAP = {"SP-1": "DEMO-CW-1", "EX-1": "DEMO-CW-2", "MT-1": "DEMO-MT-1",
            "MT-2": "DEMO-MT-2", "MT-3": "DEMO-MT-3", "MT-4": "DEMO-MT-4", "EW-1": "DEMO-CW-3",
            "TR-1": "DEMO-TR-1", "TR-2": "DEMO-TR-2", "LB-1": "DEMO-LB-1", "MC-1": "DEMO-MC-1",
            "RS-1": "DEMO-MG-1", "EM-1": "DEMO-MG-2", "EM-2": "DEMO-MG-3"}
GOV = {"schedule_type": "government_sor", "name": "Synthetic SOR", "authority": "Test PWD",
       "region": "Test State", "reference": "SYNTHETIC/ORDER/1",
       "effective_from": "2026-04-01", "source": {"document": "synthetic test schedule"}}
LIFE = {k: {"value": v, "source": SYN} for k, v in {
    "contingency_pct": 5, "quantity_range_pct_surveyed": 5,
    "quantity_range_pct_unverified": 20, "design_life_years": 20, "discount_rate_pct": 6,
    "maintenance_pct_of_capital": 2}.items()}


def test_cost_api_workflow(api, db, make, env):  # noqa: F811
    pid, h, eng = env["pid"], env["h"], env["eng"]
    org = db.get(Organization, db.get(Project, pid).organization_id)
    do = make.login(make.user(org, Role.DISTRICT_OFFICER))
    OA = f"{A}/organizations/{org.id}"
    did = api.get(f"{A}/projects/{pid}/designs", headers=h,
                  params={"candidate_id": str(env["dam"].id)}).json()[0]["id"]
    bid = api.post(f"{A}/projects/{pid}/boq", headers=h,
                   json={"design_id": did, "parameters": PARAMS}).json()["id"]
    api.put(f"{A}/projects/{pid}/boq/{bid}/items/EM-2", headers=h,
            json={"quantity": 1, "reason": "one lump-sum item (synthetic)"})

    # demonstration rates: labelled everywhere, cannot be verified or reviewed
    demo = api.post(f"{OA}/rate-schedules/demonstration", headers=h)
    assert demo.status_code == 201, demo.text
    demo = demo.json()
    assert demo["status"] == "demonstration" and demo["label"] == svc.DEMO_LABEL
    assert api.post(f"{OA}/rate-schedules/{demo['id']}/verify", headers=do,
                    json={"notes": "checked against nothing"}).status_code == 422
    maps = {k: {"rate": {"schedule_id": demo["id"], "code": c}} for k, c in DEMO_MAP.items()}
    r = api.post(f"{A}/projects/{pid}/cost-estimates", headers=h, json={
        "boq_id": bid, "region": "Test District", "mappings": maps, "parameters": LIFE})
    assert r.status_code == 201, r.text
    est = r.json()
    res = est["result"]
    assert res["contains_demonstration_rates"] and res["label"] == svc.DEMO_LABEL
    assert res["completeness"]["unpriced_codes"] == []
    assert res["double_counting"]  # DEMO-MT-1 includes labour, LB-1 is priced too
    assert res["lifecycle"]["status"] == "computed"
    assert res["capital"]["low"] < res["capital"]["expected"] < res["capital"]["high"]
    ex1 = next(ln for ln in res["lines"] if ln["code"] == "EX-1")
    assert ex1["rate"]["source_ref"] == "DEMONSTRATION"
    assert any("DEMONSTRATION RATE" in f for f in ex1["flags"])
    eid = est["id"]
    assert api.post(f"{A}/projects/{pid}/cost-estimates/{eid}/submit",
                    headers=h).status_code == 200
    rv = api.post(f"{A}/projects/{pid}/cost-estimates/{eid}/review", headers=eng,
                  json={"decision": "reviewed", "notes": "synthetic review"})
    assert rv.status_code == 422 and "DEMONSTRATION" in rv.text
    for c in ("breakdown", "lifecycle"):
        x = api.get(f"{A}/projects/{pid}/cost-estimates/{eid}/charts/{c}.svg", headers=h)
        assert x.status_code == 200 and x.text.startswith("<svg") and "DEMONSTRATION" in x.text

    # authorised schedule imported from CSV; verified by a different person
    csv_text = ("code,description,category,unit,rate,unit_qty,includes,source_ref\n"
                "S-EX,Excavation (synthetic),civil_works,cum,1000,10,labour;machinery,item 1\n"
                "S-LB,Labour (synthetic),labour,day,600,1,,item 2\n")
    up = api.post(f"{OA}/rate-schedules/import", headers=h,
                  files={"file": ("sor.csv", csv_text.encode(), "text/csv")},
                  data={"meta": _json.dumps(GOV)})
    assert up.status_code == 201, up.text
    sor = up.json()
    assert sor["status"] == "draft" and sor["version"] == 1
    assert len(sor["source"]["file"]["sha256"]) == 64 and len(sor["items"]) == 2
    assert api.post(f"{OA}/rate-schedules/{sor['id']}/verify", headers=h,
                    json={"notes": "self verification attempt"}).status_code == 403
    assert api.post(f"{OA}/rate-schedules/{sor['id']}/verify", headers=eng,
                    json={"notes": "engineer lacks rates:verify"}).status_code == 403
    v = api.post(f"{OA}/rate-schedules/{sor['id']}/verify", headers=do,
                 json={"notes": "checked against the synthetic printed copy"})
    assert v.status_code == 200 and v.json()["status"] == "verified"
    assert api.put(f"{OA}/rate-schedules/{sor['id']}/items/S-EX", headers=h, json={
        "rate": 1, "reason": "edit after verification"}).status_code == 422

    # a quotation needs supplier, date and validity
    q = {"schedule_type": "local_quotation", "name": "Synthetic quote", "authority": "Test "
         "Earthmovers", "region": "Test District", "reference": "Q-1",
         "effective_from": "2026-06-01", "source": {"supplier": "Test Earthmovers"},
         "items": [{"code": "Q-EX", "description": "Excavation quote", "category":
                    "civil_works", "unit": "m3", "rate": 120, "source_ref": "line 1"}]}
    assert api.post(f"{OA}/rate-schedules", headers=h, json=q).status_code == 422
    q["effective_to"] = "2027-06-01"
    q["source"]["quotation_date"] = "2026-06-01"
    quote = api.post(f"{OA}/rate-schedules", headers=h, json=q).json()

    # regional adjustment applied to the state schedule for this district
    adj = api.post(f"{OA}/rate-adjustments", headers=h, json={
        "name": "synthetic district factor", "target_region": "Test District",
        "base_region": "Test State", "factor": 1.1, "effective_from": "2026-01-01",
        "source": "synthetic adjustment order"}).json()
    assert api.post(f"{OA}/rate-adjustments/{adj['id']}/verify", headers=do).status_code == 200

    e2 = api.post(f"{A}/projects/{pid}/cost-estimates", headers=h, json={
        "boq_id": bid, "region": "Test District", "price_date": "2026-07-01",
        "parameters": LIFE, "mappings": {
            "EX-1": {"rate": {"schedule_id": sor["id"], "code": "S-EX"},
                     "alternatives": [{"schedule_id": quote["id"], "code": "Q-EX"}]},
            "LB-1": {"rate": {"schedule_id": sor["id"], "code": "S-LB"}},
            "SP-1": {"rate": {"schedule_id": sor["id"], "code": "S-LB"}}}})
    assert e2.status_code == 201, e2.text
    e2 = e2.json()
    r2 = e2["result"]
    ex1 = next(ln for ln in r2["lines"] if ln["code"] == "EX-1")
    assert ex1["rate"]["per_unit"] == pytest.approx(110.0)  # 1000 per 10 m3 × 1.1
    assert ex1["rate"]["adjustments"][0]["factor"] == 1.1
    assert ex1["rate_range"] == [pytest.approx(110.0), pytest.approx(120.0)]
    assert ex1["alternatives"][0]["schedule_status"] == "draft"  # quote not verified
    assert r2["unverified_rates"] and not r2["contains_demonstration_rates"]
    assert next(ln for ln in r2["lines"] if ln["code"] == "SP-1")["status"] == \
        "unit_mismatch"
    assert "MT-1" in r2["completeness"]["unpriced_codes"]
    assert r2["double_counting"]  # S-EX includes labour; LB-1 priced separately

    # a revised SOR version supersedes the old one; the estimate reports it and re-runs
    nv = api.post(f"{OA}/rate-schedules/{sor['id']}/versions", headers=h, json={
        "effective_from": "2026-06-15", "reference": "SYNTHETIC/ORDER/2"}).json()
    assert nv["version"] == 2 and nv["status"] == "draft"
    ed = api.put(f"{OA}/rate-schedules/{nv['id']}/items/S-EX", headers=h, json={
        "rate": 1200, "reason": "revised synthetic rate"}).json()
    assert next(i for i in ed["items"] if i["code"] == "S-EX")["history"][0]["changed"][
        "rate"] == [1000, 1200]
    v2 = api.post(f"{OA}/rate-schedules/{nv['id']}/verify", headers=do,
                  json={"notes": "checked revised synthetic copy"}).json()
    assert v2["superseded"] == [sor["id"]]
    eid2 = e2["id"]
    got = api.get(f"{A}/projects/{pid}/cost-estimates/{eid2}", headers=h).json()
    assert any("superseded" in s for s in got["stale"])
    assert api.post(f"{A}/projects/{pid}/cost-estimates/{eid2}/submit",
                    headers=h).status_code == 422
    rem = {"EX-1": {"rate": {"schedule_id": nv["id"], "code": "S-EX"}}, "SP-1": None}
    got = api.put(f"{A}/projects/{pid}/cost-estimates/{eid2}", headers=h,
                  json={"mappings": rem, "reason": "use revised SOR"}).json()
    assert got["calculation_run"] == 2 and got["stale"] == []
    ex1 = next(ln for ln in got["result"]["lines"] if ln["code"] == "EX-1")
    assert ex1["rate"]["per_unit"] == pytest.approx(132.0)
    runs = api.get(f"{A}/projects/{pid}/cost-estimates/{eid2}/calculations",
                   headers=h).json()
    assert [x["run"] for x in runs] == [1, 2] and runs[1]["reason"] == "use revised SOR"
    first = api.get(f"{A}/projects/{pid}/cost-estimates/{eid2}/calculations/1",
                    headers=h).json()
    assert next(ln for ln in first["result"]["lines"] if ln["code"] == "EX-1")["rate"][
        "per_unit"] == pytest.approx(110.0)  # history keeps the old rate

    # price date outside a schedule's validity is flagged
    got = api.put(f"{A}/projects/{pid}/cost-estimates/{eid2}", headers=h,
                  json={"price_date": "2026-05-01"}).json()
    ex1 = next(ln for ln in got["result"]["lines"] if ln["code"] == "EX-1")
    assert any("not in force" in f for f in ex1["flags"])

    # land from M21 affected parcels needs a water-storage run with parcels
    got = api.put(f"{A}/projects/{pid}/cost-estimates/{eid2}", headers=h, json={"land": [{
        "code": "LD-1", "description": "Land under water spread", "area_from":
        "water_storage", "rate": {"schedule_id": demo["id"], "code": "DEMO-LD-1"}}]}).json()
    ld = got["result"]["land_lines"][0]
    assert ld["status"] == "no_quantity" and any("M21" in f for f in ld["flags"])
    got = api.put(f"{A}/projects/{pid}/cost-estimates/{eid2}", headers=h, json={"land": [{
        "code": "LD-1", "description": "Land", "area_m2": {"value": 200, "source": SYN},
        "rate": {"schedule_id": demo["id"], "code": "DEMO-LD-1"}}]}).json()
    assert got["result"]["land"]["expected"] == 20000.0
    assert got["result"]["contains_demonstration_rates"]

    audit = [a for (a,) in db.execute(select(AuditLog.action))
             if a.startswith(("rates.", "cost."))]
    assert {"rates.import", "rates.verify", "rates.new_version", "cost.create",
            "cost.edit"} <= set(audit)
