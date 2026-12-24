"""M19 feasibility decisions. All module results here are SYNTHETIC and injected directly."""

import pytest

from app.feasibility import engine as fe
from app.hazards.screening import HAZARDS
from app.models.auth import Role
from app.models.hydro import AnalysisResult
from app.rules import engine

A = "/api/v1"
RULES = engine.builtin_versions("feasibility_decision")["2026.1"]


def hazards(**over):
    h = {k: {"category": "low"} for k in HAZARDS}
    h.update({k: {"category": v} for k, v in over.items()})
    return {"hazards": h, "recommended_investigations": ["Investigate"]}


def rec(status="suitable"):
    return {"alternatives": [{"structure": "check_dam", "status": status,
                              "rejection_explanations": [{"id": "CD-2", "rule":
                                                          "stream_order between 1 and 3"}]
                              if status == "not_suitable" else [],
                              "missing_parameters": []}],
            "parameter_sources": {"stream_order": "M11 evidence"}}


def perm(status="verified_obtained"):
    return {"items": [{"rule_id": "TN-WRD-STREAM", "verification": {
        "status": status, "evidence_reference": "SYN/REF/1"}}]}


LAND_GOVT = {"land_status": "government", "land_feasibility": 0.8, "parcels": [
    {"ownership_category": "government", "source_dataset_version_id": None}]}
ENV_CLEAR = {"blocking": False, "intersections": [], "required_review_flags": [],
             "risk_score": 0.0}


@pytest.fixture
def env(make, api, db):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-FEAS")["id"]
    lon0 = 77.40
    specs = {   # code: (score, rec, hazards, land, env, perm)
        "CD-A": (80, rec(), hazards(), LAND_GOVT, ENV_CLEAR, perm()),
        "CD-B": (95, rec(), hazards(flood="high"), LAND_GOVT, ENV_CLEAR, perm()),
        "CD-C": (70, rec(), None, LAND_GOVT, ENV_CLEAR, perm()),
        "CD-D": (90, rec(), hazards(), LAND_GOVT, ENV_CLEAR, perm("rejected")),
        "CD-E": (85, rec(), hazards(), {**LAND_GOVT, "land_status": "private"}, ENV_CLEAR,
                 perm()),
        "CD-F": (85, rec(), hazards(), LAND_GOVT,
                 {**ENV_CLEAR, "blocking": True, "blocking_reasons": ["footprint overlaps "
                                                                     "protected_area"],
                  "intersections": [{"action": "prohibited_without_clearance",
                                     "source_dataset_version_id": None}]}, perm()),
    }
    cands = {}
    for i, code in enumerate(specs):
        cands[code] = make.candidate(pid, "check_dam", lon0 + i * 0.002, 8.19, code=code)
    def add(kind, key):
        payload = {}
        for code, s in specs.items():
            v = s[key]
            if v is not None:
                payload[str(cands[code].id)] = v
        db.add(AnalysisResult(project_id=pid, kind=kind, params={}, params_hash="x",
                              result={"candidates": payload}))
    add("structure_recommendation", 1)
    add("hazard_screening", 2)
    add("land_analysis", 3)
    add("environmental_screening", 4)
    add("permission_checklist", 5)
    db.add(AnalysisResult(project_id=pid, kind="mcda", params={}, params_hash="x", result={
        "ranking": [{"candidate_id": str(cands[c].id), "score": s[0]}
                    for c, s in specs.items()]}))
    db.commit()
    return {"pid": pid, "h": h, "c": cands}


def test_rules_are_valid():
    assert fe.validate_rules(RULES) == []


def test_decision_statuses_and_score_cannot_override(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/feasibility/evaluate", headers=env["h"],
                 json={"candidate_ids": [str(c.id) for c in env["c"].values()]})
    assert r.status_code == 200, r.text
    out = r.json()
    st = {d["candidate_code"]: d for d in out["candidates"].values()}
    assert st["CD-A"]["status"] == "recommended_for_field_verification"
    b = st["CD-B"]
    assert b["status"] == "further_investigation_required"  # score 95 does not help
    assert any("not allowed to override" in line for line in b["explanation"])
    assert b["unresolved_issues"][0]["severity"] == "critical"
    assert st["CD-C"]["status"] == "insufficient_data"
    assert "hazard_screening" in st["CD-C"]["missing_evidence"]
    d = st["CD-D"]
    assert d["status"] == "excluded_by_verified_constraint"
    assert d["constraints"]["verified"][0]["constraint"] == "HC-PERMIT-REJECTED"
    assert st["CD-E"]["status"] == "conditionally_suitable"
    f = st["CD-F"]  # blocking overlap but the layer is not an authorised dataset
    assert f["status"] == "further_investigation_required"
    assert f["constraints"]["unverified"][0]["constraint"] == "HC-ENV-BLOCKING"
    assert set(st["CD-A"]["evidence_references"]) >= {"structure_recommendation",
                                                      "hazard_screening", "score"}
    alts = {a["candidate_code"] for a in b["alternative_nearby_candidates"]}
    assert "CD-A" in alts and "CD-D" not in alts  # only equal-or-better statuses
    assert sum(out["status_counts"].values()) == 6
    assert "No status approves" in out["notice"]


def test_compare_orders_by_status_before_score(api, env):
    api.post(f"{A}/projects/{env['pid']}/feasibility/evaluate", headers=env["h"],
             json={"candidate_ids": [str(c.id) for c in env["c"].values()]})
    ids = [str(env["c"][k].id) for k in ("CD-B", "CD-A", "CD-D")]
    cmp = api.post(f"{A}/projects/{env['pid']}/feasibility/compare", headers=env["h"],
                   json={"candidate_ids": ids}).json()
    assert [r["candidate_code"] for r in cmp["rows"]] == ["CD-A", "CD-B", "CD-D"]
    assert "status" in cmp["fields_that_differ"] and "hazards" in cmp["fields_that_differ"]
    assert cmp["rows"][1]["hazards"]["flood"] == "high"
    bad = api.post(f"{A}/projects/{env['pid']}/feasibility/compare", headers=env["h"],
                   json={"candidate_ids": [ids[0], "00000000-0000-0000-0000-000000000000"]})
    assert bad.status_code == 422


def test_engineer_verified_rejection_excludes(api, env, db):
    c = env["c"]["CD-A"]
    db.add(AnalysisResult(project_id=env["pid"], kind="structure_recommendation", params={},
                          params_hash="y", result={"candidates": {str(c.id): {
                              **rec("not_suitable"),
                              "parameter_sources": {"stream_order":
                                                    "engineer-supplied: synthetic survey"}}}}))
    db.commit()
    out = api.post(f"{A}/projects/{env['pid']}/feasibility/evaluate", headers=env["h"],
                   json={"candidate_ids": [str(c.id)]}).json()
    d = out["candidates"][str(c.id)]
    assert d["status"] == "excluded_by_verified_constraint"
    assert d["constraints"]["verified"][0]["constraint"] == "HC-TECH-NOT-SUITABLE"
