"""M36 system integration: the full workflow on SYNTHETIC fixtures, then validation of
geometry/CRS, hydrology mass balance, ranking, budget, BOQ, 3D export, documents,
security and agent authorisation. One module-scoped build keeps the suite fast.

Set JALNIVA_PROFILE_OUT=path.json to write step timings (performance profile).
"""

import ast
import io
import json
import operator
import os
import uuid

import pytest
from pypdf import PdfReader
from sqlalchemy import text

from app.agents.base import AgentContext
from app.assistant.graph import AGENTS
from app.core.exceptions import ForbiddenError
from app.core.permissions import Permission
from app.demo import seed
from app.models.auth import Role

A = "/api/v1"
PW = "Synthetic-demo-Password-1"


@pytest.fixture
def world(api, db, tmp_path):
    org, users = seed.ensure_users(db, PW)
    run = seed.build(api, org, PW, tmp_path)
    hdr = {}
    for local in seed.USERS:
        r = api.post(f"{A}/auth/login", json={"email": f"{local}@{seed.DOMAIN}", "password": PW})
        hdr[local] = {"Authorization": f"Bearer {r.json()['access_token']}"}
    return {"run": run, "pid": run.ctx["pid"], "h": hdr, "org": org, "users": users,
            "ctx": run.ctx}


def _safe_eval(expr: str, env: dict) -> float:
    ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg}

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            return env[n.id]
        if isinstance(n, ast.BinOp):
            return ops[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp):
            return ops[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in (
                "max", "min", "abs"):
            return {"max": max, "min": min, "abs": abs}[n.func.id](*[ev(a) for a in n.args])
        raise ValueError(ast.dump(n))
    return ev(ast.parse(expr, mode="eval"))


def test_end_to_end_workflow_and_validation(api, db, world):  # noqa: C901
    steps = world["run"].steps
    if os.environ.get("JALNIVA_PROFILE_OUT"):
        with open(os.environ["JALNIVA_PROFILE_OUT"], "w") as fh:
            json.dump(steps, fh, indent=2)
    failed = [s for s in steps if not s["ok"]]
    assert not failed, failed
    assert [s["step"] for s in steps][:4] == ["create project", "load datasets",
                                             "select geographical area", "terrain analysis"]
    pid, h, C = world["pid"], world["h"]["demo.admin"], world["ctx"]
    base = f"{A}/projects/{pid}"
    proj = api.get(base, headers=h).json()
    assert proj["study_area"]["type"] in ("Polygon", "MultiPolygon")
    assert proj["metric_crs_epsg"] == 32643
    inside = db.execute(text(
        "SELECT bool_and(ST_Within(c.geom, p.study_area)) FROM candidate_sites c "
        "JOIN projects p ON p.id = c.project_id WHERE p.id = :p"), {"p": pid}).scalar()
    assert inside  # every candidate inside the selected study area

    # --- field verification accepted → site evaluations re-run with field values ------
    fd = C["field_decision"]
    assert fd["site_status"] == "field_accepted"
    assert {r["kind"] for r in fd["recalculation"]["rerun"]} == {
        "structure_recommendation", "feasibility_decision"}
    assert fd["recalculation"]["field_parameters"]["land_status"] == "government"

    # --- GIS geometry and CRS --------------------------------------------------------
    for table in ("candidate_sites", "watersheds", "drainage_lines", "surveys"):
        bad = db.execute(text(
            f"SELECT count(*) FROM {table} WHERE project_id = :p AND "
            "(geom IS NULL OR NOT ST_IsValid(geom) OR ST_SRID(geom) <> 4326)"),
            {"p": pid}).scalar()
        assert bad == 0, table
    outside = db.execute(text(
        "SELECT count(*) FROM candidate_sites c WHERE c.project_id = :p AND NOT EXISTS "
        "(SELECT 1 FROM watersheds w WHERE w.project_id = :p AND w.level = 'basin' AND "
        "ST_DWithin(w.geom::geography, c.geom::geography, 100))"), {"p": pid}).scalar()
    assert outside == 0  # every candidate lies within (100 m of) the delineated basin
    lon, lat = db.execute(text("SELECT ST_X(geom), ST_Y(geom) FROM candidate_sites "
                               "WHERE project_id = :p LIMIT 1"), {"p": pid}).one()
    assert 77.0 < lon < 78.0 and 7.9 < lat < 8.6  # Kanniyakumari, lon/lat order

    # --- hydrology: runoff bounds and storage mass balance -----------------------------
    ro = api.get(f"{base}/analysis-results/{C['runoff']['id']}", headers=h).json()["result"]
    for w in ro["watersheds"]:
        for y in w["years"]:
            assert 0 <= y["runoff_mm"] <= y["rainfall_mm"]
        mm = w["runoff_mm"]
        assert mm["dependable_75pct"] <= mm["median"] <= mm["heavy"]
    ws = api.get(f"{base}/analysis-results/{C['wse']['id']}", headers=h).json()["result"]
    row = ws["candidates"][C["dam"]]
    for name, b in row["water_balance"]["scenarios"].items():
        assert abs(b["closure_error_m3"]) <= 0.5, (name, b["closure_error_m3"])
        assert b["captured_m3"] <= b["inflow_m3"] + 1e-6
    assert row["storage"]["gross_m3"] > 0

    # --- ranking consistency ----------------------------------------------------------
    rk = api.get(f"{base}/analysis-results/latest", headers=h,
                 params={"kind": "site_ranking"}).json()["result"]["ranking"]
    assert [r["rank"] for r in rk] == sorted(r["rank"] for r in rk)
    for a, b in zip(rk, rk[1:], strict=False):
        assert a["score"] >= b["score"]
    mc = api.get(f"{base}/analysis-results/latest", headers=h,
                 params={"kind": "mcda"}).json()["result"]["ranking"]
    assert all(0 <= r["score"] <= 100 for r in mc)

    # --- budget constraints -----------------------------------------------------------
    po = api.get(f"{base}/analysis-results/latest", headers=h,
                 params={"kind": "portfolio_optimization"}).json()["result"]
    eligible = {a["id"] for a in po["alternatives"] if a["eligible"]}
    assert po["portfolios"], po.get("error")
    for p in po["portfolios"].values():
        assert p["total_cost"] <= po["budget"]["value"] + 1e-6
        assert set(p["selected_ids"]) <= eligible
        assert abs(po["budget"]["value"] - p["total_cost"] - p["remaining_budget"]) < 0.01

    # --- BOQ: every computed quantity re-derived from its formula ----------------------
    boq = api.get(f"{base}/boq/{C['boq']}", headers=h).json()
    checked = 0
    for it in boq["items"]:
        if it["status"] != "computed" or not it.get("formula"):
            continue
        env = {k: v["value"] for k, v in it["inputs_used"].items()}
        assert _safe_eval(it["formula"], env) == pytest.approx(it["computed_quantity"],
                                                                rel=1e-3, abs=0.01), it["code"]
        checked += 1
    assert checked >= 5

    # --- 3D export --------------------------------------------------------------------
    import trimesh
    glb = api.get(f"{base}/viz/candidates/{C['dam']}/model.glb", headers=h)
    assert glb.status_code == 200
    scene = trimesh.load(io.BytesIO(glb.content), file_type="glb")
    assert len(scene.geometry) >= 2 and all(abs(x) < 1e7 for x in scene.bounds.flatten())
    chk = api.get(f"{base}/physical/candidates/{C['dam']}/check", headers=h).json()
    assert chk["parts"] and all(p["watertight"] for p in chk["parts"].values())

    # --- document generation ----------------------------------------------------------
    pdf = api.get(f"{base}/dpr/{C['dpr']['id']}/export.pdf", headers=h)
    txt = "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf.content)).pages)
    assert "PRELIMINARY DRAFT" in txt and "Executive summary" in txt
    letters = api.get(f"{base}/letters", headers=h).json()
    lp = api.get(f"{base}/letters/{letters[0]['id']}/export.pdf", headers=h)
    assert lp.status_code == 200 and lp.content[:4] == b"%PDF"
    z = api.get(f"{base}/documents/export.zip", headers=h)
    assert z.status_code == 200 and z.content[:2] == b"PK"

    # --- security: no project endpoint answers without a token ------------------------
    spec = api.get(f"{A}/openapi.json").json()
    unauth = []
    for path, ops in spec["paths"].items():
        if "{project_id}" not in path or "get" not in ops:
            continue
        url = path.replace("/api/v1", "").replace("{project_id}", pid)
        for seg in ("{candidate_id}", "{design_id}", "{boq_id}", "{estimate_id}", "{plan_id}",
                    "{result_id}", "{run_id}", "{case_id}", "{report_id}", "{letter_id}",
                    "{document_id}", "{watershed_id}", "{job_id}", "{conversation_id}",
                    "{photo_id}", "{segment_id}", "{product_id}", "{site_id}",
                    "{feature_id}", "{import_id}", "{package_id}", "{user_id}"):
            url = url.replace(seg, str(uuid.uuid4()))
        url = url.replace("{fmt}", "pdf").replace("{chart}", "breakdown").replace(
            "{layer}", "candidate-sites").replace("{name}", "x").replace(
            "{direction}", "upstream").replace("{number}", "1").replace(
            "{other}", "2").replace("{version}", "1").replace("{run}", "1").replace(
            "{part}", "terrain")
        r = api.get(f"{A}{url}")
        if r.status_code != 401:
            unauth.append((path, r.status_code))
    assert not unauth, unauth

    # --- role-based refusals for a field surveyor --------------------------------------
    sv = world["h"]["demo.surveyor"]
    denied = {
        ("POST", f"{base}/designs"), ("POST", f"{base}/boq"), ("POST", f"{base}/cost-estimates"),
        ("POST", f"{base}/portfolio/optimize"), ("POST", f"{base}/execution-plans"),
        ("POST", f"{base}/permit-cases"), ("POST", f"{base}/dpr"), ("POST", f"{base}/letters"),
        ("POST", f"{base}/mcda/run"), ("POST", f"{base}/permissions/verifications"),
        ("POST", f"{base}/field/sites/{C['dam']}/decision"), ("POST", f"{base}/field/assignments"),
        ("POST", f"{base}/candidates/generate"), ("POST", f"{base}/members"),
    }
    wrong = [(m, p, api.request(m, p, headers=sv, json={}).status_code) for m, p in denied]
    assert all(code == 403 for *_, code in wrong), wrong
    # restricted land layer hidden from field roles
    assert api.get(f"{base}/layers/land-parcels", headers=sv).status_code == 403

    # --- agent tool authorisation -----------------------------------------------------
    actx = AgentContext(db, uuid.UUID(pid), world["users"]["demo.surveyor"].id, None,
                        role=Role.FIELD_SURVEYOR)
    gated = [(a, t) for a in AGENTS.values() for t in a.tools.values()
             if t.permission != Permission.PROJECT_READ]
    assert gated, "write tools must declare a permission"
    for a, t in gated:
        with pytest.raises(ForbiddenError):
            a.call(actx, t.name, {k: "x" for k in t.parameters.get("required", [])})
    assert all(t.permission != Permission.PROJECT_READ for a in AGENTS.values()
               for t in a.tools.values() if t.writes)
