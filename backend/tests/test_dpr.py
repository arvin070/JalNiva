"""M32 preliminary DPR. Sites, boundaries, rates and screening rows are SYNTHETIC."""

import io
import os

from geoalchemy2.shape import from_shape
from pypdf import PdfReader
from shapely.geometry import MultiPolygon, Polygon
from sqlalchemy import text

from app.dpr import compile as dc
from app.models.auth import Role
from app.models.geo import AdministrativeBoundary
from app.models.hydro import AnalysisResult
from tests.test_boq import PARAMS, SYN
from tests.test_costing import DEMO_MAP, LIFE
from tests.test_execution import EXEC
from tests.test_water_storage import env, ll  # noqa: F401

A = "/api/v1"


def _pdf_text(data: bytes) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages)


def _populate(api, db, env):  # noqa: F811
    pid, h = env["pid"], env["h"]
    dam, pond = str(env["dam"].id), str(env["pond"].id)
    ws = api.post(f"{A}/projects/{pid}/water-storage/estimate", headers=h, json={
        "flow_job_id": env["flow"]["id"], "runoff_result_id": env["runoff"],
        "candidate_ids": [dam, pond], "dem_vertical_error_m": {"value": 0.5, "source": SYN}})
    assert ws.status_code in (200, 201), ws.text
    db.add_all([
        AnalysisResult(project_id=pid, kind="feasibility_decision", params={}, params_hash="t",
                       result={"candidates": {dam: {"status":
                                                    "recommended_for_field_verification"}}}),
        AnalysisResult(project_id=pid, kind="environmental_screening", params={},
                       params_hash="t", result={"candidates": {
                           dam: {"risk_score": 0.2, "blocking": False, "intersections": [],
                                 "not_screened_categories": ["wetland"]}}}),
        AnalysisResult(project_id=pid, kind="land_analysis", params={}, params_hash="t",
                       result={"candidates": {dam: {"land_status": "government",
                                                    "land_feasibility": 0.8,
                                                    "parcels": [{"ownership_category":
                                                                 "government"}]}}})])
    poly = Polygon([ll(0, 0), ll(0, 200), ll(200, 200), ll(200, 0)])
    db.add(AdministrativeBoundary(name="Synthetic Village", level="village", is_demo=True,
                                  origin="manual", geom=from_shape(MultiPolygon([poly]),
                                                                   srid=4326)))
    db.execute(text("UPDATE projects SET district='Kanniyakumari' WHERE id=:p"), {"p": pid})
    db.commit()
    org = api.get(f"{A}/projects/{pid}", headers=h).json()["organization_id"]
    demo = api.post(f"{A}/organizations/{org}/rate-schedules/demonstration",
                    headers=h).json()["id"]
    did = api.get(f"{A}/projects/{pid}/designs", headers=h,
                  params={"candidate_id": dam}).json()[0]["id"]
    bid = api.post(f"{A}/projects/{pid}/boq", headers=h,
                   json={"design_id": did, "parameters": PARAMS}).json()["id"]
    api.put(f"{A}/projects/{pid}/boq/{bid}/items/EM-2", headers=h,
            json={"quantity": 1, "reason": "one lump-sum item (synthetic)"})
    e = api.post(f"{A}/projects/{pid}/cost-estimates", headers=h, json={
        "boq_id": bid, "region": "Test District", "parameters": LIFE,
        "mappings": {k: {"rate": {"schedule_id": demo, "code": c}}
                     for k, c in DEMO_MAP.items()}})
    assert e.status_code == 201, e.text
    p = api.post(f"{A}/projects/{pid}/execution-plans", headers=h, json={
        "design_id": did, "start_date": "2027-01-04", "parameters": EXEC,
        "budget_stages": [{"stage": 1, "amount": 100000, "planned_release_date": "2027-01-04",
                           "source": SYN}, {"stage": 2, "amount": 200000, "source": SYN}]})
    assert p.status_code == 201, p.text


def test_site_report_sections_versions_review_and_exports(api, db, env, make):  # noqa: F811
    _populate(api, db, env)
    pid, h, eng = env["pid"], env["h"], env["eng"]
    dam = str(env["dam"].id)
    base = f"{A}/projects/{pid}/dpr"
    r = api.post(base, headers=eng, json={
        "scope": "site", "candidate_site_id": dam,
        "inputs": {"objectives": {"items": ["Recharge groundwater (synthetic)"],
                                  "source": SYN}}})
    assert r.status_code == 201, r.text
    rep = r.json()
    c = rep["content"]
    assert [s["title"] for s in c["sections"]] == [t for _, t in dc.SECTIONS]
    by = {s["id"]: s for s in c["sections"]}
    blocks = lambda sid: by[sid]["blocks"]  # noqa: E731
    txt = lambda sid: " ".join(b.get("text", "") + str(b.get("rows", "")) + str(b.get("items", "")) for b in blocks(sid))  # noqa: E731,E501
    assert "Recharge groundwater" in txt("objectives")
    assert "Synthetic Village (demo layer)" in txt("location")
    assert "CD-0001" in txt("hydrology") and "Gross storage" in str(blocks("hydrology"))
    assert "recommended_for_field_verification" in txt("site_selection")
    assert "government" in txt("land") and "wetland" in txt("environment")
    assert "DEMONSTRATION rates" in txt("cost")
    assert any(b["type"] == "gap" for b in blocks("budget"))  # nothing invented
    assert "Critical path" in txt("schedule") and "MOB" in txt("schedule")
    assert "M-DSL" in txt("maintenance") or "desilt" in txt("maintenance").lower()
    assert c["uses_demonstration_data"] and c["gap_count"] > 0
    assert any("design" in s for s in by["design"]["sources"])
    assert {b["type"] for b in blocks("model_3d")} <= {"image", "gap"}
    assert rep["version"]["status"] == "draft"
    rid = rep["id"]

    pdf = api.get(f"{base}/{rid}/export.pdf", headers=h)
    assert pdf.status_code == 200 and "PRELIMINARY-DRAFT" in pdf.headers[
        "content-disposition"]
    if os.environ.get("JALNIVA_DUMP_DIR"):  # for visual inspection of the layout
        with open(os.path.join(os.environ["JALNIVA_DUMP_DIR"], "dpr_site.pdf"), "wb") as fh:
            fh.write(pdf.content)
    t = _pdf_text(pdf.content)
    assert "PRELIMINARY DRAFT" in t and "Executive summary" in t and "Annexures" in t
    dx = api.get(f"{base}/{rid}/export.docx", headers=h)
    import docx
    d = docx.Document(io.BytesIO(dx.content))
    assert "PRELIMINARY DRAFT" in d.sections[0].header.paragraphs[0].text
    assert sum(p.style.name.startswith("Heading 1") for p in d.paragraphs) == 19

    # review: by someone other than the compiler, and demonstration data acknowledged
    assert api.post(f"{base}/{rid}/versions/1/review", headers=h, json={
        "decision": "approve", "reviewer_designation": "EE (synthetic)"}).status_code == 409
    assert api.post(f"{base}/{rid}/versions/1/submit", headers=eng).status_code == 200
    assert api.post(f"{base}/{rid}/versions/1/review", headers=eng, json={
        "decision": "approve", "reviewer_designation": "x"}).status_code == 403
    assert api.post(f"{base}/{rid}/versions/1/review", headers=h, json={
        "decision": "approve", "reviewer_designation": "EE (synthetic)"}).status_code == 422
    ok = api.post(f"{base}/{rid}/versions/1/review", headers=h, json={
        "decision": "approve", "reviewer_designation": "Executive Engineer (synthetic)",
        "notes": "Approved for circulation; demonstration rates acknowledged."})
    assert ok.status_code == 200 and ok.json()["version"]["status"] == "approved"
    t = _pdf_text(api.get(f"{base}/{rid}/export.pdf", headers=h).content)
    assert "PRELIMINARY DRAFT" not in t and "Not a technical sanction" in t

    # recompiling makes a new draft; the approved version stays exportable
    v2 = api.post(f"{base}/{rid}/compile", headers=eng).json()
    assert v2["version"]["version"] == 2 and v2["version"]["status"] == "draft"
    assert [v["status"] for v in v2["versions"]] == ["approved", "draft"]
    assert api.get(f"{base}/{rid}/export.pdf", headers=h,
                   params={"version": 1}).headers["x-report-status"] == "approved"
    # a tampered stored version is refused
    db.execute(text("UPDATE dpr_versions SET content = jsonb_set(content, '{title}', "
                    "'\"x\"') WHERE version = 2"))
    db.commit()
    assert api.get(f"{base}/{rid}/export.pdf", headers=h).status_code == 409

    # surveyors can read but not compile
    org = api.get(f"{A}/projects/{pid}", headers=h).json()["organization_id"]
    from app.models.auth import Organization
    sv = make.user(db.get(Organization, org), Role.FIELD_SURVEYOR)
    api.post(f"{A}/projects/{pid}/members", headers=h,
             json={"user_id": str(sv.id), "role": "field_surveyor"})
    svh = make.login(sv)
    assert api.get(base, headers=svh).status_code == 200
    assert api.post(base, headers=svh, json={"scope": "district"}).status_code == 403


def test_village_and_district_plans(api, db, env):  # noqa: F811
    _populate(api, db, env)
    pid, eng = env["pid"], env["eng"]
    base = f"{A}/projects/{pid}/dpr"
    assert api.post(base, headers=eng, json={"scope": "village", "village": "Nowhere"}
                    ).status_code == 422
    v = api.post(base, headers=eng, json={"scope": "village", "village": "synthetic village"})
    assert v.status_code == 201, v.text
    codes = {c["code"] for c in v.json()["content"]["candidates"]}
    assert "CD-0001" in codes and "demonstration boundary" in v.json()["content"]["title"]
    d = api.post(base, headers=eng, json={"scope": "district"}).json()
    assert d["content"]["title"].endswith("Kanniyakumari")
    assert len(d["content"]["candidates"]) == 3
    assert api.get(f"{base}/{d['id']}/export.docx", headers=eng).status_code == 200
    assert len(api.get(base, headers=eng).json()) == 2
