"""M18 permission and compliance engine. Sites, facts and records are SYNTHETIC."""

import copy

import pytest

from app.compliance import engine as ce
from app.models.auth import Role
from app.models.hydro import AnalysisResult
from app.rules import engine

A = "/api/v1"
REG = engine.builtin_versions("permission_registry")["2026.1"]


def test_seed_registry_is_valid_and_unverified():
    assert ce.validate_registry(REG) == []
    assert {r["status"] for r in REG["rules"]} == {"unverified_template"}
    assert {r["department"] for r in REG["rules"]} == {
        "panchayat", "revenue", "water_resources", "rural_development", "forest", "environment"}
    for r in REG["rules"]:
        assert r["officer_designation"].endswith("(verify)")
        assert "contact" not in str(r).lower()


def test_validation_rules():
    bad = copy.deepcopy(REG)
    gov = next(r for r in bad["rules"] if r["id"] == "TN-GOVT-LAND")
    gov["status"] = "verified"  # without an official instrument
    assert any("must name its official source" in e for e in ce.validate_registry(bad))
    cyc = copy.deepcopy(REG)
    next(r for r in cyc["rules"] if r["id"] == "TN-PANCHAYAT")["depends_on"] = ["TN-RD-MGNREGS"]
    assert "depends_on contains a cycle" in ce.validate_registry(cyc)


def test_three_valued_applicability_and_order():
    rule = next(r for r in REG["rules"] if r["id"] == "TN-PANCHAYAT")
    assert ce.applicability(rule, {"land_categories": ["community"]})[0] == "applicable"
    assert ce.applicability(rule, {"land_categories": ["private"]})[0] == "undetermined"
    assert ce.applicability(rule, {"land_categories": ["private"],
                                   "executing_agency": "water_resources"})[0] == "not_applicable"
    seq = ce.order(REG["rules"], {"TN-WRD-STREAM", "TN-GOVT-LAND", "TN-FOREST-LAND"})
    assert seq.index("TN-WRD-STREAM") > max(seq.index("TN-GOVT-LAND"),
                                            seq.index("TN-FOREST-LAND"))


@pytest.fixture
def env(make, api, db):
    org = make.org()
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, admin, code="KK-PERM")["id"]
    officer, analyst = make.user(org, Role.DISTRICT_OFFICER), make.user(org, Role.GIS_ANALYST)
    api.post(f"{A}/projects/{pid}/members", headers=admin,
             json={"user_id": str(analyst.id), "role": "gis_analyst"})
    dam = make.candidate(pid, "check_dam", 77.41, 8.19, code="CD-0001")
    bare = make.candidate(pid, "farm_pond", 77.42, 8.18, method="area", code="FP-0001")
    # SYNTHETIC upstream results for the dam: land parcels and environmental overlaps.
    db.add(AnalysisResult(project_id=pid, kind="land_analysis", params={}, params_hash="x",
                          result={"candidates": {str(dam.id): {
                              "land_status": "mixed", "land_feasibility": 0.6,
                              "acquisition_risk_flags": [
                                  "private_land_needs_consent_or_acquisition"],
                              "parcels": [{"ownership_category": "government", "survey_number": "1",
                                           "subdivision": None, "village": "Synthetic",
                                           "affected_total_m2": 100, "ownership_verified": False},
                                          {"ownership_category": "private", "survey_number": "2",
                                           "subdivision": None, "village": "Synthetic",
                                           "affected_total_m2": 50,
                                           "ownership_verified": False}]}}}))
    db.add(AnalysisResult(project_id=pid, kind="environmental_screening", params={},
                          params_hash="x", result={"candidates": {str(dam.id): {
                              "intersections": [{"category": "forest"}],
                              "not_screened_categories": []}}}))
    db.commit()
    return {"pid": pid, "admin": admin, "do": make.login(officer), "an": make.login(analyst),
            "dam": dam, "bare": bare}


def checklist(api, env, **body):
    r = api.post(f"{A}/projects/{env['pid']}/permissions/checklist", headers=env["admin"],
                 json={"candidate_ids": [str(env["dam"].id), str(env["bare"].id)], **body})
    assert r.status_code == 200, r.text
    return r.json()


def items(out, cand):
    return {i["rule_id"]: i for i in out["candidates"][str(cand.id)]["items"]}


def test_checklist_from_module_facts(api, env):
    out = checklist(api, env)
    d = items(out, env["dam"])
    assert {k for k, v in d.items() if v["applicability"] == "applicable"} == {
        "TN-FOREST-LAND", "TN-PRIVATE-LAND", "TN-GOVT-LAND", "TN-WRD-STREAM"}
    assert d["TN-PANCHAYAT"]["applicability"] == "undetermined"
    assert d["TN-PANCHAYAT"]["facts_missing"] == ["executing_agency"]
    assert "TN-WETLAND" not in d  # environmental layers known; no wetland overlap
    assert sorted(d["TN-WRD-STREAM"]["waiting_on"]) == ["TN-FOREST-LAND", "TN-GOVT-LAND",
                                                        "TN-PRIVATE-LAND"]
    assert all(i["verification"]["status"] == "not_verified" for i in d.values())
    assert out["warnings"] and "unverified" in out["warnings"][0]
    fac = out["candidates"][str(env["dam"].id)]["fact_sources"]
    assert fac["land_categories"].startswith("M17") and fac["env_overlaps"].startswith("M16")
    # No M16/M17 results: land and environment rules stay undetermined, not dropped.
    b = items(out, env["bare"])
    assert b["TN-FOREST-LAND"]["applicability"] == "undetermined"
    # A farm pond does not impound, but with no environmental data a water-body overlap
    # cannot be ruled out, so the WRD rule is undetermined rather than dropped.
    assert b["TN-WRD-STREAM"]["applicability"] == "undetermined"


def test_project_facts_documents_and_verification(api, env):
    pf = {"funding_scheme": "MGNREGS", "executing_agency": "panchayat",
          "_source": "Synthetic project brief"}
    assert api.post(f"{A}/projects/{env['pid']}/permissions/checklist", headers=env["admin"],
                    json={"candidate_ids": [str(env["dam"].id)],
                          "project_facts": {"funding_scheme": "MGNREGS"}}).status_code == 422
    out = checklist(api, env, project_facts=pf)
    d = items(out, env["dam"])
    assert d["TN-RD-MGNREGS"]["applicability"] == "applicable"
    assert d["TN-RD-MGNREGS"]["waiting_on"] == ["TN-PANCHAYAT"]

    base = f"{A}/projects/{env['pid']}/permissions"
    bad = api.post(f"{base}/documents", headers=env["an"], json={
        "rule_id": "TN-PANCHAYAT", "document_id": "invented-doc", "title": "x" * 5,
        "reference": "SYN/1"})
    assert bad.status_code == 422
    ok = api.post(f"{base}/documents", headers=env["an"], json={
        "rule_id": "TN-PANCHAYAT", "document_id": "panchayat-resolution",
        "title": "Synthetic Gram Sabha resolution", "reference": "SYN/GS/2026/01"})
    assert ok.status_code == 201 and "does not mean" in ok.json()["note"]
    miss = api.get(f"{base}/missing-documents", headers=env["an"],
                   params={"candidate_id": str(env["dam"].id)}).json()
    assert not any(m["document_id"] == "panchayat-resolution" for m in miss["missing_documents"])
    assert any(m["document_id"] == "forest-proposal" for m in miss["missing_documents"])

    v = {"rule_id": "TN-PANCHAYAT", "status": "verified_obtained",
         "officer_designation": "Block Development Officer (synthetic)",
         "evidence_reference": "SYN/BDO/2026/77 dated 2026-12-20"}
    assert api.post(f"{base}/verifications", headers=env["an"], json=v).status_code == 403
    assert api.post(f"{base}/verifications", headers=env["do"],
                    json={**v, "status": "approved"}).status_code == 422
    assert api.post(f"{base}/verifications", headers=env["do"], json=v).status_code == 201
    d = items(checklist(api, env, project_facts=pf), env["dam"])
    assert d["TN-PANCHAYAT"]["verification"]["status"] == "verified_obtained"
    assert d["TN-RD-MGNREGS"]["waiting_on"] == []
    assert d["TN-PANCHAYAT"]["documents"][0]["status"] == "registered"

    agent = f"{A}/projects/{env['pid']}/agents/land-legal"
    tools = {t["name"] for t in api.get(agent, headers=env["an"]).json()["tools"]}
    assert tools == {"permission_checklist", "missing_documents", "next_steps", "land_summary",
                     "sites_by_land_status", "permission_status"}  # last two added in M34
    nxt = api.post(agent, headers=env["an"], json={
        "tool": "next_steps", "arguments": {"candidate_id": str(env["dam"].id)}}).json()
    assert any(x["rule_id"] == "TN-RD-MGNREGS" for x in nxt["answer"])
    land = api.post(agent, headers=env["an"], json={
        "tool": "land_summary", "arguments": {"candidate_id": str(env["dam"].id)}}).json()
    assert land["answer"]["land_status"] == "mixed" and "Not legal advice" in land["guardrails"][0]
