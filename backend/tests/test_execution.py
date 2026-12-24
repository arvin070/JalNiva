"""M28 execution planning. Outputs, crews, lead times, calendars and records are SYNTHETIC
test values."""

from datetime import date

import pytest

from app.execution import engine as xe
from app.execution import service as svc
from app.rules import engine
from tests.test_boq import PARAMS, SYN
from tests.test_water_storage import env  # noqa: F401

A = "/api/v1"
TPL = engine.builtin_versions("execution_template")["2026.1"]


def task(i, kind="work", work=0, rate=0, depends=(), **kw):
    return {"id": i, "name": i, "kind": kind, "work": work, "rate": rate,
            "depends": list(depends), "calendar": kw.pop("calendar", "working"),
            "season": kw.pop("season", False), "stage": kw.pop("stage", 1),
            "crew": kw.pop("crew", None), "machines": None, **kw}


MON_SAT = {"working_weekdays": [0, 1, 2, 3, 4, 5]}


def test_template_is_valid():
    assert svc.validate_template(TPL) == []
    bad = {**TPL, "templates": {"x": {"tasks": [
        {"id": "A", "kind": "work", "depends": ["B"]},
        {"id": "B", "kind": "work", "depends": ["A"]}], "maintenance": []}}}
    assert any("cycle" in e for e in svc.validate_template(bad))


def test_cpm_float_and_critical_path():
    ts = [task("A", "fixed", 2), task("P", "procurement", 10, calendar="calendar"),
          task("B", work=100, rate=20, depends=["A", "P"]),
          task("M", "milestone", depends=["B"])]
    s = xe.schedule(ts, date(2026, 6, 1), MON_SAT, {})  # Monday
    r = s["tasks"]
    assert r["P"]["ef"] == 10 and r["B"]["es"] == 10  # waits for procurement
    assert r["B"]["ef"] - r["B"]["es"] == 6  # 5 working days + Sunday 14 Jun skipped
    assert r["A"]["float_days"] > 0 and s["critical"] == ["P", "B", "M"]


def test_restricted_months_labour_and_budget_stage():
    ts = [task("B", work=100, rate=20, season=True)]
    s = xe.schedule(ts, date(2026, 9, 28), {**MON_SAT, "restricted_months": [10]}, {})
    d = s["calendar"].day
    assert d(s["tasks"]["B"]["es"]) == date(2026, 9, 28)
    assert d(s["tasks"]["B"]["ef"] - 1) >= date(2026, 11, 1)  # October skipped
    half = xe.schedule([task("C", work=100, rate=20, crew=5)], date(2026, 6, 1),
                       {**MON_SAT, "labour_availability_by_month": {"6": 0.5}}, {})
    assert half["tasks"]["C"]["ef"] - half["tasks"]["C"]["es"] == 11  # 10 days + 1 Sunday
    staged = xe.schedule([task("D", "fixed", 1, stage=2)], date(2026, 6, 1), MON_SAT, {2: 9})
    assert staged["tasks"]["D"]["es"] == 9


def test_task_rows_flag_missing_inputs_not_assumed():
    tasks, skipped = xe.task_rows(TPL["templates"]["check_dam"]["tasks"],
                                  {"SP-1": 100.0, "EX-1": 50.0}, {})
    by = {t["id"]: t for t in tasks}
    assert "output_clearance_m2_per_day" in by["CLR"]["missing"] and by["CLR"]["work"] == 0
    assert "BOQ MT-1 quantity" in by["BOD"]["missing"]
    _, sk = xe.task_rows(TPL["templates"]["farm_pond"]["tasks"], {"SP-1": 1.0}, {})
    assert {s["id"] for s in sk} == {"PRL", "LIN"}  # unlined pond: no lining tasks


def test_season_edges_and_cash_flow():
    assert svc._season_edges([10, 11, 12]) == (9, 1)
    assert svc._season_edges([12, 1, 2]) == (11, 3)
    assert svc._season_edges([]) == (None, None)
    ts = [task("A", "fixed", 4, cost_codes=["X"])]
    s = xe.schedule(ts, date(2026, 6, 1), MON_SAT, {})
    cf = xe.cash_flow(ts, s, s["calendar"], {"X": 1000.0},
                      [{"date": "2026-06-01", "amount": 600}])
    assert cf["months"][0]["cumulative_spend"] == 1000.0
    assert cf["shortfall_months"] == ["2026-06"]


EXEC = {k: {"value": v, "source": SYN} for k, v in {
    "working_weekdays": [0, 1, 2, 3, 4, 5], "restricted_months": [10, 11, 12],
    "labour_availability_by_month": {"3": 0.5}, "labour_pool_persons": 12,
    "machines_available": 1, "output_clearance_m2_per_day": 200,
    "output_excavation_m3_per_day": 40, "output_body_m3_per_day": 4,
    "output_backfill_m3_per_day": 20, "output_restoration_m2_per_day": 100,
    "crew_general_persons": 6, "crew_masonry_persons": 10, "duration_days_mobilisation": 3,
    "duration_days_curing": 7, "lead_time_days_materials": 14,
    "desilting_interval_years": 3, "major_inspection_interval_years": 5}.items()}


def test_execution_api_gates_and_agent(api, db, env):  # noqa: F811
    pid, h, eng = env["pid"], env["h"], env["eng"]
    dam = str(env["dam"].id)
    did = api.get(f"{A}/projects/{pid}/designs", headers=h,
                  params={"candidate_id": dam}).json()[0]["id"]
    bid = api.post(f"{A}/projects/{pid}/boq", headers=h,
                   json={"design_id": did, "parameters": PARAMS}).json()["id"]
    body = {"design_id": did, "start_date": "2027-01-04", "parameters": EXEC,
            "budget_stages": [{"stage": 1, "amount": 100000, "planned_release_date":
                               "2027-01-04", "source": SYN},
                              {"stage": 2, "amount": 200000, "source": SYN}]}
    assert api.post(f"{A}/projects/{pid}/execution-plans", headers=h, json={
        **body, "parameters": {"made_up": {"value": 1, "source": SYN}}}).status_code == 422
    r = api.post(f"{A}/projects/{pid}/execution-plans", headers=eng, json=body)
    assert r.status_code == 201, r.text
    p = r.json()
    plan = p["plan"]
    assert plan["complete"], plan["missing_parameters"]
    assert plan["boq_revision"] == 1 and plan["critical_path"][-1] == "IN2"
    by = {t["id"]: t for t in plan["tasks"]}
    assert by["BOD"]["early_start"] >= by["IN1"]["early_start"]
    assert all(t["critical"] == (t["total_float_days"] <= 0) for t in plan["tasks"])
    assert plan["procurement"][0]["place_order_by"] <= plan["procurement"][0]["needed_by"]
    assert any("stage 2 has no planned release date" in w for w in plan["warnings"])
    pid_ = p["id"]
    # gates: nothing is ready without recorded permissions, sanctions and releases
    rd = p["readiness"]["tasks"]
    assert rd["MOB"]["status"] == "blocked"
    assert any("technical sanction" in b for b in rd["MOB"]["blockers"])
    assert any("permission" in b for b in rd["MOB"]["blockers"])
    base = f"{A}/projects/{pid}/execution-plans/{pid_}"
    start = {"record_type": "progress", "task_id": "MOB", "outcome": "started",
             "reference": "MB 1 p.1", "record_date": "2027-01-04"}
    nr = api.post(f"{base}/progress", headers=eng, json=start)
    assert nr.status_code == 422 and "not ready" in nr.text
    assert api.post(f"{base}/approvals", headers=eng, json={
        "record_type": "technical_sanction", "reference": "TS 1/2027 (synthetic)",
        "officer_designation": "Executive Engineer (synthetic)",
        "record_date": "2027-01-02"}).status_code == 403  # engineer cannot record sanctions
    for rt, extra in (("technical_sanction", {}), ("administrative_approval", {}),
                      ("budget_release", {"stage": 1, "amount": 100000})):
        x = api.post(f"{base}/approvals", headers=h, json={
            "record_type": rt, "reference": f"{rt} ref (synthetic)",
            "officer_designation": "officer (synthetic)", "record_date": "2027-01-02",
            **extra})
        assert x.status_code == 201, x.text
    rd = api.get(base, headers=h).json()["readiness"]["tasks"]["MOB"]
    assert rd["status"] == "blocked" and all("permission" in b for b in rd["blockers"])
    # officer verifications of every applicable permission requirement (synthetic)
    ck = api.post(f"{A}/projects/{pid}/permissions/checklist", headers=h,
                  json={"candidate_ids": [dam]}).json()
    for it in ck["candidates"][dam]["items"]:
        v = api.post(f"{A}/projects/{pid}/permissions/verifications", headers=h, json={
            "candidate_site_id": dam, "rule_id": it["rule_id"],
            "status": "verified_not_required", "officer_designation": "officer (synthetic)",
            "evidence_reference": "synthetic verification note"})
        assert v.status_code == 201, v.text
    rd = api.get(base, headers=h).json()["readiness"]
    assert rd["tasks"]["MOB"]["status"] == "ready_to_start", rd["tasks"]["MOB"]
    assert rd["tasks"]["PRC"]["status"] == "ready_to_start"
    assert rd["tasks"]["CLR"]["status"] == "blocked"  # waits for MOB
    assert api.post(f"{base}/progress", headers=eng, json=start).status_code == 201
    done = api.post(f"{base}/progress", headers=eng, json={**start, "outcome": "completed"})
    assert done.json()["readiness"]["tasks"]["CLR"]["status"] == "ready_to_start"
    # stage 2 work stays blocked until that release is recorded
    rd = api.get(base, headers=h).json()["readiness"]["tasks"]
    assert any("stage 2" in b for b in rd["BOD"]["blockers"])
    # revoking the technical sanction blocks again
    recs = api.get(f"{base}/records", headers=h).json()
    ts = next(x for x in recs if x["record_type"] == "technical_sanction")
    rv = api.post(f"{base}/records/{ts['id']}/revoke", headers=h,
                  json={"reason": "synthetic revocation"}).json()
    assert rv["readiness"]["tasks"]["CLR"]["status"] == "blocked"

    svg = api.get(f"{base}/gantt.svg", headers=h)
    assert svg.status_code == 200 and "critical" in svg.text and "MOB" in svg.text
    mt = api.get(f"{base}/maintenance", headers=h, params={"years": 6}).json()
    acts = {e["id"] for e in mt["events"]}
    assert {"M-PRE", "M-POST", "M-DSL", "M-STR"} <= acts
    assert all(e["date"][5:7] in ("09", "01") for e in mt["events"])
    assert sum(e["id"] == "M-DSL" for e in mt["events"]) == 2  # years 3 and 6
    ics = api.get(f"{base}/maintenance.ics", headers=h)
    assert ics.text.startswith("BEGIN:VCALENDAR") and "VEVENT" in ics.text
    # a BOQ change makes the plan stale until regenerated
    api.put(f"{A}/projects/{pid}/boq/{bid}/parameters", headers=h, json={
        "parameters": {"working_space_m": {"value": 2, "source": SYN}}})
    assert api.get(base, headers=h).json()["stale"]
    rg = api.post(f"{base}/regenerate", headers=eng).json()
    assert rg["stale"] == [] and rg["revision"] == 2

    ag = f"{A}/projects/{pid}/agents/execution-planning"
    tools = {t["name"] for t in api.get(ag, headers=h).json()["tools"]}
    assert tools == {"critical_path", "task_readiness", "procurement_schedule",
                     "resource_peaks", "maintenance_calendar"}
    cp = api.post(ag, headers=h, json={"tool": "critical_path",
                                       "arguments": {"plan_id": pid_}}).json()
    assert cp["answer"]["critical_path"] and cp["citations"][0]["execution_plan"] == pid_
    tr = api.post(ag, headers=h, json={"tool": "task_readiness",
                                       "arguments": {"plan_id": pid_, "task_id": "CLR"}})
    assert tr.json()["answer"]["tasks"]["CLR"]["status"] == "blocked"


@pytest.mark.parametrize("st", ["check_dam", "farm_pond", "percolation_tank"])
def test_every_template_schedules_with_full_inputs(st):
    boq = {"SP-1": 100, "EX-1": 200, "MT-1": 50, "EW-1": 80, "RS-1": 100, "EM-1": 60}
    p = xe.evaluate_parameters({**EXEC, "duration_days_inlet_works": {"value": 4,
                                                                      "source": SYN},
                                "lead_time_days_lining": {"value": 10, "source": SYN},
                                "output_lining_m2_per_day": {"value": 50, "source": SYN}})
    tasks, _ = xe.task_rows(TPL["templates"][st]["tasks"], boq, p)
    assert not [t for t in tasks if t["missing"]]
    s = xe.schedule(tasks, date(2027, 1, 4), p, {})
    assert s["finish_day"] > 0 and s["critical"]
