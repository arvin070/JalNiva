"""M14 AI-assisted ranking. All candidates and outcome labels here are SYNTHETIC test data;
the API marks any model trained on them as demonstration-only."""

import numpy as np
import pytest

from app.core.exceptions import ValidationAppError
from app.ml import train as tr
from app.models.auth import Role

A = "/api/v1"


def test_spatial_blocks_and_sufficiency_floors():
    g = tr.spatial_blocks(np.array([[100, 100], [1900, 100], [2100, 100], [100, 2500]]), 2000)
    assert g[0] == g[1] != g[2] and len(set(g)) == 3
    with pytest.raises(ValidationAppError, match="Not enough verified"):
        # Caller asks for 5 labels, but the floor of 30 still applies.
        tr.check_sufficient(np.array([1] * 10 + [0] * 10), min_labels=5, min_per_class=1)
    tr.check_sufficient(np.array([1] * 20 + [0] * 20), min_labels=30, min_per_class=8)


@pytest.mark.parametrize("algorithm", ["random_forest", "xgboost"])
def test_training_with_spatial_cv_and_shap(algorithm):
    from app.ml.features import FEATURES
    rng = np.random.RandomState(0)
    n = 60
    x = np.full((n, len(FEATURES)), np.nan)
    j = FEATURES.index("recharge_index")
    x[:, j] = rng.uniform(0, 1, n)
    x[:, FEATURES.index("runoff_mm")] = rng.uniform(0, 50, n)
    y = (x[:, j] > 0.5).astype(int)
    xy = np.column_stack([rng.uniform(0, 10000, n), rng.uniform(0, 10000, n)])
    out = tr.train(x, y, xy, algorithm=algorithm, block_m=2500, folds=4)
    assert out["metrics"]["summary"]["accuracy"]["mean"] > 0.8
    shap_imp = out["importance"]["mean_abs_shap"]
    assert max(shap_imp, key=shap_imp.get) == "recharge_index"
    assert "not independent field validation" in out["metrics"]["caution"]


@pytest.fixture
def env(make, api):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-ML")["id"]
    rng = np.random.RandomState(1)
    cands = []
    for i in range(40):
        rech = float(rng.uniform(0, 1))
        c = make.candidate(pid, "check_dam", 77.30 + (i % 8) * 0.03, 8.10 + (i // 8) * 0.03,
                           code=f"CD-{i + 1:04d}", score=50, evidence={
                               "recharge": rech, "runoff_mm": float(rng.uniform(5, 50)),
                               "infiltration": float(rng.uniform(0, 1)),
                               "upstream_area_km2": 3.0, "stream_order": 2,
                               "channel_slope_pct": 3.0})
        c.indicators = {"factors": {"slope": float(rng.uniform(0.3, 1))}}
        cands.append((c, rech))
    make.db.commit()
    ids = [str(c.id) for c, _ in cands]
    api.post(f"{A}/projects/{pid}/mcda/run", headers=h, json={"candidate_ids": ids[:5]})
    return {"pid": pid, "h": h, "cands": cands, "ids": ids}


def test_baseline_ranking_uses_m13(api, env):
    r = api.post(f"{A}/projects/{env['pid']}/ranking", headers=env["h"],
                 json={"candidate_ids": env["ids"][:5]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["basis"].startswith("M13 MCDA baseline")
    assert [x["rank"] for x in out["ranking"]] == list(range(1, 6))
    top = out["ranking"][0]
    assert 0 < top["evidence_completeness"] < 1 and top["uncertainty"]["class"] in (
        "low", "moderate", "high")
    checks = " ".join(top["recommended_field_checks"])
    assert "depth to water" in checks and "land records" in checks and "Geotechnical" in checks


def test_labels_must_be_real_world_and_sufficient(api, env):
    c0 = env["ids"][0]
    bad = api.post(f"{A}/projects/{env['pid']}/outcomes", headers=env["h"], json={
        "candidate_site_id": c0, "successful": True, "label_origin": "rule_generated",
        "verification_source": "M12 said suitable"})
    assert bad.status_code == 422
    ok = api.post(f"{A}/projects/{env['pid']}/outcomes", headers=env["h"], json={
        "candidate_site_id": c0, "successful": True, "label_origin": "field_inspection",
        "verification_source": "Synthetic test inspection report 001"})
    assert ok.status_code == 201 and ok.json()["is_demo"] is True
    r = api.post(f"{A}/projects/{env['pid']}/models/train", headers=env["h"], json={})
    assert r.status_code == 422 and "non-demonstration" in r.json()["error"]["message"]
    r = api.post(f"{A}/projects/{env['pid']}/models/train", headers=env["h"],
                 json={"allow_demo_labels": True})
    assert r.status_code == 422 and "Not enough verified" in r.json()["error"]["message"]


def test_model_training_ranking_and_agent(api, env):
    for c, rech in env["cands"]:
        api.post(f"{A}/projects/{env['pid']}/outcomes", headers=env["h"], json={
            "candidate_site_id": str(c.id), "successful": rech > 0.5,
            "label_origin": "monitoring_record",
            "verification_source": "Synthetic monitoring record for automated tests"})
    m = api.post(f"{A}/projects/{env['pid']}/models/train", headers=env["h"],
                 json={"allow_demo_labels": True, "block_size_m": 4000})
    assert m.status_code == 201, m.text
    model = m.json()
    assert model["trained_on_demo_data"] is True and "DEMONSTRATION" in model["warning"]
    assert model["metrics"]["summary"]["accuracy"]["folds"] >= 2
    r = api.post(f"{A}/projects/{env['pid']}/ranking", headers=env["h"],
                 json={"candidate_ids": env["ids"][:6], "model_id": model["id"]}).json()
    assert r["basis"].startswith("trained random_forest") and r["warnings"]
    assert r["ranking"][0]["explanation"][0]["feature"]

    base = f"{A}/projects/{env['pid']}/agents/site-selection"
    desc = api.get(base, headers=env["h"]).json()
    assert {t["name"] for t in desc["tools"]} >= {"top_candidates", "explain_candidate",
                                                  "field_checks", "compare_candidates"}
    top = api.post(base, headers=env["h"], json={"tool": "top_candidates",
                                                  "arguments": {"limit": 2}}).json()
    assert len(top["answer"]) == 2 and top["citations"]
    cid = r["ranking"][0]["candidate_id"]
    ex = api.post(base, headers=env["h"], json={"tool": "explain_candidate",
                                                 "arguments": {"candidate_id": cid}}).json()
    assert "ranked 1" in ex["answer"] and "not approved designs" in ex["guardrails"][0]
    assert api.post(base, headers=env["h"], json={"tool": "approve_site",
                                                   "arguments": {}}).status_code == 422
