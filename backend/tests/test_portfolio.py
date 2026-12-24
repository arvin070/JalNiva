"""M27 portfolio optimisation. Budgets, households, costs and screening rows are SYNTHETIC
test values."""

import pytest

from app.models.hydro import AnalysisResult
from app.portfolio import engine as pe
from app.portfolio import service as svc
from tests.test_boq import PARAMS, SYN
from tests.test_costing import DEMO_MAP, LIFE
from tests.test_water_storage import env  # noqa: F401

A = "/api/v1"


def alt(i, site, b, cost, cap, vil=(), **kw):
    return {"id": i, "site": site, "label": i, "benefit_m3": b, "cost": cost,
            "lifecycle_pv": cost * 1.2, "life_years": 20, "runoff_cap_m3": cap,
            "villages": list(vil), "land": 0.8, "env_risk": 0.1, "readiness": 0.5,
            "cost_per_m3": cost * 1.2 / (b * 20), **kw}


UP = {"sA": {"sA"}, "sB": {"sA", "sB"}, "sC": {"sC"}}  # A drains into B


def test_upstream_sets_are_transitive():
    net = {"a": {"downstream": "b"}, "b": {"downstream": "c"}, "c": {"downstream": None},
           "d": {"downstream": None}}
    up = svc.upstream_sets(net)
    assert up["c"] == {"a", "b", "c"} and up["b"] == {"a", "b"} and up["d"] == {"d"}


def test_shared_upstream_runoff_is_not_double_counted():
    alts = [alt("A", "sA", 100, 50, 100), alt("B", "sB", 150, 80, 150)]
    out = pe.optimise(alts, {"budget": 1000}, {}, UP)
    mb = out["portfolios"]["maximum_benefit"]
    # A's water also reaches B: together they conserve at most B's catchment runoff
    assert mb["water_conserved_m3"] == 150.0
    assert mb["selected_ids"] == ["B"]  # tie-break: A adds nothing, so it is not bought
    rej = mb["decisions"]["rejected"][0]
    assert rej["id"] == "A" and any("shared upstream runoff" in r for r in rej["reasons"])
    forced = pe.optimise([{**alts[0], "must_include": True}, alts[1]], {"budget": 1000}, {},
                         UP)["portfolios"]["maximum_benefit"]
    assert forced["standalone_sum_m3"] == 250 and forced["water_conserved_m3"] == 150
    assert forced["shared_runoff_deduction_m3"] == 100
    assert forced["binding_runoff_constraints"][0]["site"] == "sB"


def test_three_portfolios_budget_and_reasons():
    alts = [alt("A", "sA", 100, 50, 100, ["V1"]), alt("B", "sB", 150, 80, 150, ["V2"]),
            alt("C", "sC", 60, 40, 60, ["V2"])]
    out = pe.optimise(alts, {"budget": 130}, {"V1": 10, "V2": 20}, UP)
    p = out["portfolios"]
    assert p["maximum_benefit"]["selected_ids"] == ["B", "C"]
    assert p["maximum_benefit"]["remaining_budget"] == 10
    assert out["max_achievable_m3"] == 210
    assert p["minimum_cost"]["target_m3"] == 168 and "80%" in p["minimum_cost"][
        "target_basis"]
    assert p["minimum_cost"]["water_conserved_m3"] >= 168
    a = next(r for r in p["maximum_benefit"]["decisions"]["rejected"] if r["id"] == "A")
    assert any("exceeds the remaining budget" in r for r in a["reasons"])
    for name in p:
        d = p[name]["decisions"]
        assert {x["id"] for x in d["selected"] + d["rejected"]} == {"A", "B", "C"}
        assert p[name]["total_cost"] <= 130
    assert p["balanced"]["households_covered"] == 30  # V2 counted once
    again = pe.optimise(alts, {"budget": 130}, {"V1": 10, "V2": 20}, UP)
    assert again == out  # deterministic


def test_alternatives_at_one_site_are_exclusive_and_villages_required():
    alts = [alt("D1", "s1", 100, 50, 500), alt("D2", "s1", 120, 70, 500),
            alt("E", "s2", 40, 30, 40, ["Priority"])]
    up = {"s1": {"s1"}, "s2": {"s2"}}
    p = pe.optimise(alts, {"budget": 100}, {"Priority": 5}, up)["portfolios"]
    assert p["maximum_benefit"]["selected_ids"] == ["D2", "E"] or \
        p["maximum_benefit"]["selected_ids"] == ["D2"]
    assert sum(i in ("D1", "D2") for i in p["maximum_benefit"]["selected_ids"]) == 1
    req = pe.optimise(alts, {"budget": 100, "priority_villages": ["Priority"],
                             "priority_mode": "require"}, {"Priority": 5},
                      up)["portfolios"]["maximum_benefit"]
    assert "E" in req["selected_ids"] and req["priority_villages_missed"] == []
    d1 = next(r for r in req["decisions"]["rejected"] if r["id"] == "D1")
    assert any("same site" in r for r in d1["reasons"]) or any(
        "budget" in r for r in d1["reasons"])


def test_infeasible_constraints_are_diagnosed():
    alts = [alt("A", "sA", 100, 50, 100, must_include=True),
            alt("C", "sC", 60, 40, 60)]
    out = pe.optimise(alts, {"budget": 30}, {}, UP)
    assert out["infeasible"] and "mandatory alternatives cost" in out["infeasible"][0]
    out = pe.optimise(alts[1:], {"budget": 100, "conservation_target_m3": 1000}, {}, UP)
    mc = out["portfolios"]["minimum_cost"]
    assert mc["status"] == "infeasible" and any("exceeds the maximum" in r
                                                for r in mc["reasons"])
    assert out["portfolios"]["maximum_benefit"]["status"] == "solved"


# ---------------------------------------------------------------- API ------------------

POND_PARAMS = {k: {"value": v, "source": SYN} for k, v in {
    "working_space_m": 1.0, "bulking_factor": 1.25, "disposal_lead_km": 2.0,
    "spoil_reuse_fraction": 0.5, "labour_days_per_m3_excavation": 0.5,
    "excavator_output_m3_per_h": 20.0}.items()}
POND_MAP = {"SP-1": "DEMO-CW-1", "EX-1": "DEMO-CW-2", "EW-1": "DEMO-CW-3",
            "MT-1": "DEMO-MT-5", "TR-1": "DEMO-TR-1", "LB-1": "DEMO-LB-1",
            "MC-1": "DEMO-MC-1", "RS-1": "DEMO-MG-1", "EM-1": "DEMO-MG-3"}


def test_portfolio_api_and_agent(api, db, env):  # noqa: F811
    pid, h, eng = env["pid"], env["h"], env["eng"]
    dam, pond = str(env["dam"].id), str(env["pond"].id)
    ws = api.post(f"{A}/projects/{pid}/water-storage/estimate", headers=h, json={
        "flow_job_id": env["flow"]["id"], "runoff_result_id": env["runoff"],
        "candidate_ids": [dam, pond],
        "dem_vertical_error_m": {"value": 0.5, "source": SYN}}).json()
    sc = api.post(f"{A}/projects/{pid}/scenarios/run", headers=h, json={
        "water_storage_result_id": ws["id"], "runoff_result_id": env["runoff"]})
    assert sc.status_code == 200, sc.text
    # synthetic screening results (stand-ins for M16, M17, M19 runs)
    feas = {c: {"candidate_code": "x", "status": "recommended_for_field_verification",
                "unresolved_issues": []} for c in (dam, pond)}
    feas[pond]["status"] = "conditionally_suitable"
    db.add_all([
        AnalysisResult(project_id=pid, kind="feasibility_decision", params={}, params_hash="t",
                       result={"candidates": feas}),
        AnalysisResult(project_id=pid, kind="environmental_screening", params={},
                       params_hash="t", result={"candidates": {
                           dam: {"risk_score": 0.2, "blocking": False},
                           pond: {"risk_score": 0.1, "blocking": False}}}),
        AnalysisResult(project_id=pid, kind="land_analysis", params={}, params_hash="t",
                       result={"candidates": {
                           dam: {"land_status": "government", "land_feasibility": 0.8},
                           pond: {"land_status": "private", "land_feasibility": 0.5}}})])
    db.commit()
    org = api.get(f"{A}/projects/{pid}", headers=h).json()["organization_id"]
    demo = api.post(f"{A}/organizations/{org}/rate-schedules/demonstration",
                    headers=h).json()["id"]
    designs = {}
    for cand, params, mapping, manual in ((dam, PARAMS, DEMO_MAP, "EM-2"),
                                          (pond, POND_PARAMS, POND_MAP, "EM-1")):
        did = api.get(f"{A}/projects/{pid}/designs", headers=h,
                      params={"candidate_id": cand}).json()[0]["id"]
        designs[cand] = did
        bid = api.post(f"{A}/projects/{pid}/boq", headers=h,
                       json={"design_id": did, "parameters": params}).json()["id"]
        api.put(f"{A}/projects/{pid}/boq/{bid}/items/{manual}", headers=h,
                json={"quantity": 1, "reason": "one lump-sum item (synthetic)"})
        e = api.post(f"{A}/projects/{pid}/cost-estimates", headers=h, json={
            "boq_id": bid, "region": "Test District", "parameters": LIFE,
            "mappings": {k: {"rate": {"schedule_id": demo, "code": c}}
                         for k, c in mapping.items()}})
        assert e.status_code == 201, e.text
        assert not e.json()["result"]["completeness"]["unpriced_codes"], e.json()["result"]
    body = {"budget": {"value": 1e9, "source": "synthetic allocation"},
            "villages": {"Village A": {"households": 120, "source": SYN},
                         "Village B": {"households": 80, "source": SYN}},
            "service_areas": {dam: {"villages": ["Village A", "Village B"], "source": SYN},
                              pond: {"villages": ["Village B"], "source": SYN}},
            "priority_villages": ["Village B"]}
    # demonstration costs are refused unless explicitly allowed
    r = api.post(f"{A}/projects/{pid}/portfolio/optimize", headers=h, json=body).json()
    assert all(not a["eligible"] and any("DEMONSTRATION" in x for x in a["excluded_because"])
               for a in r["alternatives"])
    assert api.post(f"{A}/projects/{pid}/portfolio/optimize", headers=eng,
                    json=body).status_code == 403
    body["allow_demonstration_costs"] = True
    r = api.post(f"{A}/projects/{pid}/portfolio/optimize", headers=h, json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["label"].startswith("DEMONSTRATION")
    elig = [a for a in out["alternatives"] if a["eligible"]]
    assert len(elig) == 2, out["excluded"]
    assert out["benefit"]["scenario"] == "dependable_75pct"
    mb = out["portfolios"]["maximum_benefit"]
    assert mb["status"] == "solved" and mb["sites"] >= 1
    assert mb["water_conserved_m3"] <= mb["standalone_sum_m3"] + 0.1
    assert mb["remaining_budget"] == pytest.approx(1e9 - mb["total_cost"], abs=0.01)
    assert mb["households_covered"] <= 200
    for p in out["portfolios"].values():
        d = p["decisions"]
        assert {x["id"] for x in d["selected"] + d["rejected"]} == set(designs.values())
        assert all(x["reasons"] for x in d["selected"] + d["rejected"])
    cheap = min(a["cost"] for a in elig)
    small = api.post(f"{A}/projects/{pid}/portfolio/optimize", headers=h, json={
        **body, "budget": {"value": cheap - 1, "source": SYN}}).json()
    smb = small["portfolios"]["maximum_benefit"]
    assert smb["selected_ids"] == [] and all(
        any("remaining budget" in x for x in r["reasons"]) for r in smb["decisions"]["rejected"])
    bad = api.post(f"{A}/projects/{pid}/portfolio/optimize", headers=h, json={
        **body, "allow_demonstration_costs": False, "must_include": [designs[dam]]})
    assert bad.status_code == 422 and "not eligible" in bad.text
    assert api.post(f"{A}/projects/{pid}/portfolio/optimize", headers=h, json={
        **body, "budget": {"value": 1}}).status_code == 422  # budget needs a source
    runs = api.get(f"{A}/projects/{pid}/portfolio/runs", headers=h).json()
    assert len(runs) == 3
    got = api.get(f"{A}/projects/{pid}/portfolio/runs/{out['id']}", headers=h).json()
    assert got["portfolios"] == out["portfolios"]

    # Cost Optimization Agent
    ag = f"{A}/projects/{pid}/agents/cost-optimization"
    desc = api.get(ag, headers=eng).json()
    assert {t["name"] for t in desc["tools"]} == {"compare_portfolios", "explain_alternative",
                                                   "shared_runoff", "budget_what_if"}
    assert any("does not allocate" in g for g in desc["guardrails"])
    cmp = api.post(ag, headers=eng, json={"tool": "compare_portfolios",
                                          "arguments": {"run_id": out["id"]}}).json()
    assert set(cmp["answer"]["portfolios"]) == {"maximum_benefit", "minimum_cost",
                                                "balanced"}
    ex = api.post(ag, headers=eng, json={"tool": "explain_alternative", "arguments": {
        "run_id": out["id"], "design_id": designs[dam]}}).json()
    assert ex["answer"]["eligible"] and set(ex["answer"]["portfolios"]) == {
        "maximum_benefit", "minimum_cost", "balanced"}
    assert any(c.get("source") == "water_storage" for c in ex["citations"])
    wi = api.post(ag, headers=eng, json={"tool": "budget_what_if", "arguments": {
        "run_id": out["id"], "budget": cheap - 1}}).json()
    assert wi["answer"]["saved"] is False
    assert wi["answer"]["portfolios"]["maximum_benefit"]["total_cost"] == 0
    assert len(api.get(f"{A}/projects/{pid}/portfolio/runs", headers=h).json()) == 3
    sr = api.post(ag, headers=eng, json={"tool": "shared_runoff", "arguments": {}}).json()
    assert "connected_sites" in sr["answer"]
