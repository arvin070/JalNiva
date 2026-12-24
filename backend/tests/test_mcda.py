"""M13 AHP + TOPSIS. Candidates and criterion values are SYNTHETIC."""

import numpy as np
import pytest

from app.core.exceptions import ValidationAppError
from app.mcda import methods
from app.models.auth import Role

A = "/api/v1"
CONSISTENT = [[1, 3, 5], [1 / 3, 1, 5 / 3], [1 / 5, 3 / 5, 1]]


def test_ahp_consistent_matrix():
    r = methods.ahp(CONSISTENT, ["a", "b", "c"])
    assert r["weights"]["a"] == pytest.approx(15 / 23, abs=1e-4)
    assert r["weights"]["c"] == pytest.approx(3 / 23, abs=1e-4)
    assert r["consistency_ratio"] == pytest.approx(0, abs=1e-6) and r["consistent"]


def test_ahp_inconsistent_and_invalid():
    bad = [[1, 9, 1 / 9], [1 / 9, 1, 9], [9, 1 / 9, 1]]
    assert methods.ahp(bad, ["a", "b", "c"])["consistency_ratio"] > 0.1
    with pytest.raises(ValidationAppError, match="reciprocal"):
        methods.ahp([[1, 3], [3, 1]], ["a", "b"])
    with pytest.raises(ValidationAppError, match="1/9–9"):
        methods.ahp([[1, 20], [1 / 20, 1]], ["a", "b"])


def test_topsis_dominance_cost_criteria_and_ties():
    x = np.array([[10.0, 1.0], [5.0, 5.0], [1.0, 10.0]])  # benefit, cost
    res = methods.topsis(x, np.array([0.5, 0.5]), np.array([True, False]))
    assert res["closeness"][0] == pytest.approx(1.0) and res["closeness"][2] == pytest.approx(0)
    assert res["contributions"][0].sum() == pytest.approx(100)
    assert methods.ranks(np.array([50, 80, 80, 10])).tolist() == [3, 1, 1, 4]
    s = methods.sensitivity(x, np.array([0.5, 0.5]), np.array([True, False]), ["a", "b"],
                            "vector", 20)
    assert s["stable"] and len(s["cases"]) == 4


@pytest.fixture
def env(make, api):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-MCDA")["id"]
    mk = lambda code, slope, runoff, rech, infil, lon: make.candidate(  # noqa: E731
        pid, "check_dam", lon, 8.19, code=code,
        evidence={"runoff_mm": runoff, "recharge": rech, "infiltration": infil,
                  "stream_order": 2, "channel_slope_pct": 3.0, "upstream_area_km2": 3.0})
    cands = [mk("CD-0001", 0.9, 40, 0.8, 0.3, 77.41), mk("CD-0002", 0.5, 20, 0.5, 0.5, 77.42),
             mk("CD-0003", 0.2, 10, 0.2, 0.8, 77.43)]
    for c, slope in zip(cands, (0.9, 0.5, 0.2), strict=True):
        c.indicators = {"factors": {"slope": slope, "low_infiltration":
                                    1 - c.rationale["infiltration"],
                                    "infiltration": c.rationale["infiltration"]}}
    make.db.commit()
    return {"pid": pid, "h": h, "ids": [str(c.id) for c in cands]}


def run(api, env, **body):
    return api.post(f"{A}/projects/{env['pid']}/mcda/run", headers=env["h"],
                    json={"candidate_ids": env["ids"], **body})


def test_default_run_is_provisional_and_ranked(api, env):
    r = run(api, env)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["weights"]["status"] == "provisional" and "PROVISIONAL" in out["warnings"][0]
    assert [x["candidate_code"] for x in out["ranking"]] == ["CD-0001", "CD-0002", "CD-0003"]
    top = out["ranking"][0]
    assert 0 <= top["score"] <= 100 and set(top["contributions"]) == {
        "terrain", "runoff", "recharge_potential", "soil"}
    assert set(out["criteria_dropped"]) >= {"accessibility", "estimated_cost",
                                            "environmental_risk", "land_feasibility"}
    assert out["sensitivity"]["cases"]


def test_user_values_need_sources_and_change_ranking(api, env):
    vals = {env["ids"][0]: {"estimated_cost": 100}, env["ids"][1]: {"estimated_cost": 10},
            env["ids"][2]: {"estimated_cost": 12}}
    assert run(api, env, criterion_values=vals).status_code == 422
    out = run(api, env, criterion_values=vals, weights={"estimated_cost": 1.0, "terrain": 0.01},
              criterion_sources={"estimated_cost": "Synthetic engineer estimate"}).json()
    assert out["ranking"][0]["candidate_code"] == "CD-0002"
    assert out["weights"]["status"] == "user_defined"


def test_mandatory_exclusions_are_separate(api, env):
    out = run(api, env, exclusions={"exclude_candidate_ids": [env["ids"][0]],
                                    "exclude_reason": "Synthetic: site inside a temple tank"}
              ).json()
    assert [e["candidate_code"] for e in out["excluded"]] == ["CD-0001"]
    assert all(x["candidate_code"] != "CD-0001" for x in out["ranking"])
    # M12 marks CD-0003 not suitable (stream order 5) → excluded from M13.
    api.post(f"{A}/projects/{env['pid']}/recommendations", headers=env["h"], json={
        "candidate_ids": [env["ids"][2]],
        "site_parameters": {env["ids"][2]: {"stream_order": 5, "_source": "synthetic"}}})
    out = run(api, env).json()
    ex = {e["candidate_code"]: e["reasons"] for e in out["excluded"]}
    assert "CD-0003" in ex and "CD-2" in ex["CD-0003"][0]


def test_ahp_weights_and_recalculation(api, env):
    base = run(api, env).json()
    ahp = {"criteria": ["terrain", "runoff", "recharge_potential"],
           "matrix": [[1, 9, 1 / 9], [1 / 9, 1, 9], [9, 1 / 9, 1]]}
    r = api.post(f"{A}/projects/{env['pid']}/mcda/{base['id']}/recalculate",
                 headers=env["h"], json={"ahp": ahp})
    assert r.status_code == 422 and "consistency ratio" in r.json()["error"]["message"]
    ahp["matrix"] = CONSISTENT
    r = api.post(f"{A}/projects/{env['pid']}/mcda/{base['id']}/recalculate",
                 headers=env["h"], json={"ahp": ahp}).json()
    assert r["recalculated_from"] == base["id"] and r["weights"]["source"] == "ahp"
    assert {c["criterion"] for c in r["criteria_used"]} == {"terrain", "runoff",
                                                           "recharge_potential"}
    assert api.get(f"{A}/mcda/defaults", headers=env["h"]).json()["weights_status"] == \
        "provisional"
