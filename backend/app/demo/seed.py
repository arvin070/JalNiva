"""Reproducible Kanniyakumari DEMONSTRATION project (M36), built through the real API.

    JALNIVA_DEMO_PASSWORD=... uv run python -m app.demo.seed [--reset] [--report out.json]

Every dataset, site, rate, boundary, reference and approval record created here is a
SYNTHETIC FIXTURE: datasets are flagged is_demo, names carry "(demo)" or "(synthetic)",
and costs use the labelled demonstration rate schedule. Nothing here is real data about
Kanniyakumari; the synthetic terrain is only placed at Kanniyakumari coordinates (UTM 43N).

The seed drives the same HTTP API the frontend uses (in-process), step by step, and
records which steps succeeded, so it doubles as an end-to-end workflow check.
"""

import argparse
import json
import os
import sys
import tempfile
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.security import hash_password
from app.db.session import _session_factory
from app.ingest import synthetic
from app.models.auth import Membership, Organization, Role, User
from app.models.project import Project

A = "/api/v1"
ORG_SLUG = "jalniva-demo"
CODE = "KK-DEMO"
SYN = "synthetic demonstration fixture"
USERS = {  # email local part -> role
    "demo.admin": Role.ADMINISTRATOR, "demo.officer": Role.DISTRICT_OFFICER,
    "demo.engineer": Role.CIVIL_ENGINEER, "demo.reviewer": Role.CIVIL_ENGINEER,
    "demo.gis": Role.GIS_ANALYST, "demo.surveyor": Role.FIELD_SURVEYOR}
DOMAIN = "jalniva-demo.example.com"


def f(value, unit=None, source="record"):
    return {"value": value, "unit": unit, "source": source}


def sv(d: dict) -> dict:
    return {k: {"value": v, "source": SYN} for k, v in d.items()}


CHECK_DAM = {
    "bed_level_m": f(42.0, "m"), "stream_width_m": f(800, "cm"), "bank_height_m": f(2.5, "m"),
    "foundation_strata": f("weathered rock at 1.2 m (synthetic)"),
    "foundation_depth_to_hard_strata_m": f(1.2, "m"), "material_option": f("masonry"),
    "crest_length_m": f(10, "m"), "weir_height_m": f(1.5, "m"), "crest_width_m": f(0.6, "m"),
    "upstream_slope_h_per_v": f(0, "h:v"), "downstream_slope_h_per_v": f(0.5, "h:v"),
    "upstream_sections": f([{"chainage_m": 0, "area_m2": 12}, {"chainage_m": 50, "area_m2": 8},
                            {"chainage_m": 100, "area_m2": 0}])}
BOQ = sv({"working_space_m": 1.0, "bulking_factor": 1.25, "disposal_lead_km": 2.0,
          "material_lead_km": 10.0, "material_density_t_per_m3": 2.3,
          "cement_bags_per_m3": 1.5, "sand_m3_per_m3": 0.3, "stone_m3_per_m3": 1.1,
          "labour_days_per_m3_body": 1.2, "labour_days_per_m3_excavation": 0.5,
          "excavator_output_m3_per_h": 20.0})
DEMO_MAP = {"SP-1": "DEMO-CW-1", "EX-1": "DEMO-CW-2", "MT-1": "DEMO-MT-1",
            "MT-2": "DEMO-MT-2", "MT-3": "DEMO-MT-3", "MT-4": "DEMO-MT-4", "EW-1": "DEMO-CW-3",
            "TR-1": "DEMO-TR-1", "TR-2": "DEMO-TR-2", "LB-1": "DEMO-LB-1", "MC-1": "DEMO-MC-1",
            "RS-1": "DEMO-MG-1", "EM-1": "DEMO-MG-2", "EM-2": "DEMO-MG-3"}
LIFE = sv({"contingency_pct": 5, "quantity_range_pct_surveyed": 5,
           "quantity_range_pct_unverified": 20, "design_life_years": 20,
           "discount_rate_pct": 6, "maintenance_pct_of_capital": 2})
EXEC = sv({"working_weekdays": [0, 1, 2, 3, 4, 5], "restricted_months": [10, 11, 12],
           "labour_availability_by_month": {"3": 0.5}, "labour_pool_persons": 12,
           "machines_available": 1, "output_clearance_m2_per_day": 200,
           "output_excavation_m3_per_day": 40, "output_body_m3_per_day": 4,
           "output_backfill_m3_per_day": 20, "output_restoration_m2_per_day": 100,
           "crew_general_persons": 6, "crew_masonry_persons": 10,
           "duration_days_mobilisation": 3, "duration_days_curing": 7,
           "lead_time_days_materials": 14, "desilting_interval_years": 3,
           "major_inspection_interval_years": 5})


class Run:
    def __init__(self, api: TestClient):
        self.api, self.steps, self.ctx = api, [], {}

    def step(self, name: str, fn) -> Any:
        t0 = time.perf_counter()
        try:
            out = fn()
            self.steps.append({"step": name, "ok": True,
                               "seconds": round(time.perf_counter() - t0, 2)})
            return out
        except Exception as exc:  # noqa: BLE001 — recorded and reported, never hidden
            self.steps.append({"step": name, "ok": False,
                               "seconds": round(time.perf_counter() - t0, 2),
                               "error": f"{type(exc).__name__}: {str(exc)[:400]}",
                               "trace": traceback.format_exc(limit=3)[-800:]})
            return None

    def call(self, method: str, path: str, h: dict, ok=(200, 201, 202), **kw) -> Any:
        r = self.api.request(method, f"{A}{path}", headers=h, **kw)
        if r.status_code not in ok:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        j = r.json() if r.headers.get("content-type", "").startswith("application/json") \
            else r.content
        if isinstance(j, dict) and j.get("status") in ("queued", "running") and \
                j.get("id") and "/projects/" in path:
            j = self.wait(path.split("/")[2], j["id"], h)
        if isinstance(j, dict) and j.get("status") == "failed":
            raise RuntimeError(f"{path} job failed: {j.get('error')}")
        return j

    def wait(self, pid: str, job_id: str, h: dict, timeout: float = 600) -> dict:
        """Processing jobs run on the API's worker threads; poll until they finish."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            j = self.api.get(f"{A}/projects/{pid}/jobs/{job_id}", headers=h).json()
            if j.get("status") not in ("queued", "running"):
                return j
            time.sleep(0.5)
        raise TimeoutError(f"job {job_id} did not finish in {timeout:.0f} s")


def ensure_users(db, password: str) -> tuple[Organization, dict[str, User]]:
    org = db.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
    if org is None:
        org = Organization(name="JALNIVA Demonstration (synthetic fixtures)", slug=ORG_SLUG)
        db.add(org)
        db.flush()
    users = {}
    for local, role in USERS.items():
        email = f"{local}@{DOMAIN}"
        u = db.scalar(select(User).where(User.email == email))
        if u is None:
            u = User(email=email, full_name=f"{local.split('.')[1].title()} (demo account)",
                     password_hash=hash_password(password), designation="Demo account")
            db.add(u)
            db.flush()
            db.add(Membership(user_id=u.id, organization_id=org.id, role=role))
        else:
            u.password_hash = hash_password(password)
        users[local] = u
    db.commit()
    return org, users


def build(api: TestClient, org: Organization, password: str, work: Path) -> Run:
    R = Run(api)

    def login(local):
        r = api.post(f"{A}/auth/login", json={"email": f"{local}@{DOMAIN}",
                                              "password": password})
        r.raise_for_status()
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    H = {k: login(k) for k in USERS}
    h, eng, rev, off = H["demo.admin"], H["demo.engineer"], H["demo.reviewer"], \
        H["demo.officer"]
    C = R.ctx

    def project():
        p = R.call("POST", "/projects", h, json={
            "organization_id": str(org.id), "code": CODE,
            "name": "Kanniyakumari demonstration watershed (synthetic)",
            "district": "Kanniyakumari", "state": "Tamil Nadu",
            "description": "DEMONSTRATION project built from synthetic fixtures to show the "
                           "JALNIVA workflow. Not real survey, ownership or approval data."})
        C["pid"] = p["id"]
        me = {u["email"]: u["user_id"] for u in R.call("GET", f"/organizations/{org.id}/members",
                                                         h)}
        for local, role in USERS.items():
            if role not in (Role.ADMINISTRATOR, Role.DISTRICT_OFFICER):
                R.call("POST", f"/projects/{p['id']}/members", h, ok=(200, 201, 409), json={
                    "user_id": me[f"{local}@{DOMAIN}"], "role": role.value})
    R.step("create project", project)
    if "pid" not in C:
        return R
    pid = C["pid"]
    base = f"/projects/{pid}"
    sub = synthetic.subsurface_fixtures(work / "sub")

    def upload(kind, slug, path, name):
        ds = R.call("POST", "/datasets", h, json={
            "project_id": pid, "slug": slug, "name": f"{name} (demo)", "kind": kind,
            "source_name": "JALNIVA synthetic fixture generator", "is_demo": True,
            "license": "synthetic — no licence restrictions"})
        with open(path, "rb") as fh:
            return R.call("POST", f"/datasets/{ds['id']}/upload", h,
                          files={"file": (path.name, fh)})["version"]

    def datasets():
        C["dem"] = upload("dem", "valley", synthetic.valley_dem(work / "synthetic_v.tif"),
                          "Synthetic valley DEM 30 m")
        C["lulc"] = upload("lulc", "lulc", synthetic.lulc_raster(work / "synthetic_lulc.tif"),
                           "Synthetic land use")
        C["rain"] = upload("rainfall", "rain", synthetic.rainfall_series_csv(
            work / "synthetic_r.csv"), "Synthetic daily rainfall 12 years")
        C["soil"] = upload("soil", "soil", sub["soil"], "Synthetic soil map")
        C["wells"] = upload("groundwater", "wells", sub["wells"], "Synthetic wells")
    R.step("load datasets", datasets)

    def study_area():
        # the synthetic DEM's extent (120 cells × 30 m from its UTM 43N origin)
        from pyproj import Transformer
        t = Transformer.from_crs(32643, 4326, always_xy=True)
        x0, y0, size = 765000.0, 910000.0, 120 * 30.0
        ring = [list(t.transform(x, y)) for x, y in
                ((x0, y0 - size), (x0 + size, y0 - size), (x0 + size, y0), (x0, y0),
                 (x0, y0 - size))]
        R.call("PATCH", f"/projects/{pid}", h, json={
            "study_area": {"type": "Polygon", "coordinates": [ring]},
            "metric_crs_epsg": 32643})
    R.step("select geographical area", study_area)

    R.step("terrain analysis", lambda: C.__setitem__("ter", R.call(
        "POST", f"{base}/terrain", h, json={"dem_version_id": C["dem"]["id"],
                                             "products": ["valley", "slope_pct"],
                                             "radius_m": 90})))
    R.step("flow routing", lambda: C.__setitem__("flow", R.call(
        "POST", f"{base}/hydrology/flow", h, json={"dem_version_id": C["dem"]["id"]})))
    R.step("delineate watersheds", lambda: C.__setitem__("ws", R.call(
        "POST", f"{base}/hydrology/watersheds", h, json={
            "flow_job_id": C["flow"]["id"], "max_basins": 1, "subwatersheds": True,
            "sub_min_area_km2": 1.0})))
    R.step("extract drainage", lambda: C.__setitem__("dr", R.call(
        "POST", f"{base}/drainage", h, json={"flow_job_id": C["flow"]["id"],
                                             "threshold_km2": 0.3,
                                             "compare_reference": False})))

    def subsurface():
        R.call("POST", f"{base}/groundwater/import", h,
               json={"dataset_version_id": C["wells"]["id"], "id_column": "well_id"})
        C["gw"] = R.call("POST", f"{base}/soil-groundwater", h, json={
            "dem_version_id": C["dem"]["id"],
            "soil": {"version_id": C["soil"]["id"], "hsg_field": "hsg",
                     "texture_field": "texture"},
            "groundwater": {"min_wells": 6, "max_distance_m": 3000}})
    R.step("soil and groundwater", subsurface)

    def runoff():
        R.call("POST", f"{base}/rainfall/import", h, json={
            "dataset_version_id": C["rain"]["id"], "station_column": "station"})
        fc = R.call("GET", f"{base}/watersheds", h, params={"job_id": C["ws"]["id"]})
        basin = next(x for x in fc["features"] if x["properties"]["level"] == "basin")
        comp = [{"land_use": "woods_good", "hsg": "B", "fraction": 0.5},
                {"land_use": "row_crops_straight_good", "hsg": "C", "fraction": 0.5}]
        C["runoff_event"] = R.call("POST", f"{base}/runoff/estimate", h, json={
            "watershed_ids": [basin["id"]], "rainfall": {"mode": "event", "depth_mm": 100},
            "cn": {"composition": comp}})
        C["runoff"] = R.call("POST", f"{base}/runoff/estimate", h, json={
            "watershed_ids": [basin["id"]], "amc": "auto",
            "rainfall": {"mode": "season", "season": "ne_monsoon"},
            "cn": {"composition": comp}})
    R.step("calculate runoff", runoff)

    def candidates():
        job = R.call("POST", f"{base}/candidates/generate", h, json={
            "drainage_job_id": C["dr"]["id"], "watershed_job_id": C["ws"]["id"],
            "terrain_job_id": C["ter"]["id"], "groundwater_job_id": C["gw"]["id"],
            "runoff_result_id": C["runoff_event"]["id"],
            "lulc": {"version_id": C["lulc"]["id"],
                     "class_map": {"1": "agriculture", "2": "agriculture", "9": "built_up"}},
            "rules": {"recharge_structure": {"min_recharge_index": 0.3},
                      "percolation_tank": {"min_recharge_index": 0.0,
                                           "min_infiltration_index": 0.0,
                                           "slope_pct": [0.0, 8.0]}}})
        fc = R.call("GET", f"{base}/candidates", h, params={"job_id": job["id"]})
        C["cands"] = fc["features"]
        if not C["cands"]:
            raise RuntimeError("no candidates were generated")
    R.step("generate candidate sites", candidates)
    by_type: dict[str, list] = {}
    for x in C.get("cands", []):
        by_type.setdefault(x["properties"]["structure_type"], []).append(x["id"])
    first_dam = (by_type.get("check_dam") or [None])[0]
    # the designed check dam is always among the screened and ranked sites
    ids = ([first_dam] if first_dam else []) + [
        x["id"] for x in C.get("cands", []) if x["id"] != first_dam][:11]

    R.step("recommend structures", lambda: R.call("POST", f"{base}/recommendations", eng,
                                                  json={"candidate_ids": ids}))
    R.step("hazard screening", lambda: R.call("POST", f"{base}/hazards/screen", h,
                                              json={"candidate_ids": ids}))
    R.step("environmental screening", lambda: R.call(
        "POST", f"{base}/environment/screen", h,
        json={"candidate_ids": ids, "flow_job_id": C["flow"]["id"]}))
    R.step("land feasibility", lambda: R.call("POST", f"{base}/land/analyse", h, json={
        "candidate_ids": ids, "flow_job_id": C["flow"]["id"]}))
    R.step("identify permissions", lambda: C.__setitem__("checklist", R.call(
        "POST", f"{base}/permissions/checklist", eng, json={"candidate_ids": ids[:4]})))
    R.step("rank sites (MCDA)", lambda: R.call("POST", f"{base}/mcda/run", h,
                                               json={"candidate_ids": ids}))
    R.step("rank sites (ML/ensemble)", lambda: R.call("POST", f"{base}/ranking", h,
                                                      json={"candidate_ids": ids}))
    R.step("feasibility decision", lambda: R.call("POST", f"{base}/feasibility/evaluate", h,
                                                  json={"candidate_ids": ids}))
    dam = first_dam or (ids or [None])[0]
    C["dam"] = dam

    def field():
        # M35: assignment → device sync by the surveyor → officer accepts (re-runs M12/M19)
        me = {u["email"]: u["user_id"] for u in R.call(
            "GET", f"/organizations/{org.id}/members", h)}
        sv_id = me[f"demo.surveyor@{DOMAIN}"]
        a = R.call("POST", f"{base}/field/assignments", eng, json={
            "candidate_site_id": dam, "assignee_id": sv_id,
            "instructions": "Verify channel, soil and land use (synthetic demonstration)"})
        lon, lat = next(x["geometry"]["coordinates"] for x in C["cands"] if x["id"] == dam)
        sub = str(uuid.uuid4())
        out = R.call("POST", f"{base}/field/sync", H["demo.surveyor"], json={
            "device_id": "demo-tablet", "operations": [{
                "op_id": str(uuid.uuid4()), "submission_id": sub, "candidate_site_id": dam,
                "assignment_id": a["id"], "surveyor_id": sv_id, "data": {
                    "gps": {"lat": lat, "lon": lon, "accuracy_m": 4.5,
                            "captured_at": "2026-12-20T09:30:00+05:30", "source": "device"},
                    "measurements": {"channel_width_m": {"value": 8.0, "unit": "m"},
                                     "terrain_slope_pct": {"value": 3.0, "unit": "%"}},
                    "soil": {"hsg": "C", "texture": "sandy clay loam (synthetic)"},
                    "stream": {"flow_status": "seasonal", "flow_marks_m": 1.1},
                    "land_remarks": {"ownership_observed": "government",
                                     "notes": "synthetic observation"},
                    "notes": "DEMONSTRATION field record"}}]})
        if out["results"][0]["result"] != "created":
            raise RuntimeError(f"field sync: {out['results'][0]}")
        d = R.call("POST", f"{base}/field/sites/{dam}/decision", off, json={
            "decision": "accept", "reasons": "Synthetic demonstration field data accepted",
            "officer_designation": "District Officer (demo)"})
        C["field_decision"] = d
    R.step("record field verification", field)

    def design():
        d = R.call("POST", f"{base}/designs", eng, json={
            "structure_type": "check_dam",
            "title": "Check dam concept (DEMONSTRATION input values)",
            "inputs": CHECK_DAM, "candidate_site_id": dam})
        R.call("POST", f"{base}/designs/{d['id']}/submit", eng)
        R.call("POST", f"{base}/designs/{d['id']}/review", h, json={
            "decision": "concept_reviewed", "notes": "Demonstration review (synthetic)"})
        C["design"] = d["id"]
    R.step("conceptual design", design)
    R.step("water storage estimate", lambda: C.__setitem__("wse", R.call(
        "POST", f"{base}/water-storage/estimate", h, json={
            "flow_job_id": C["flow"]["id"], "runoff_result_id": C["runoff"]["id"],
            "candidate_ids": [dam], "dem_vertical_error_m": {"value": 0.5, "source": SYN},
            "percolation_mm_day": {"value": 4.0, "source": SYN}})))
    R.step("generate 3D model", lambda: R.call(
        "GET", f"{base}/viz/candidates/{dam}/model.glb", h))

    def cost():
        boq = R.call("POST", f"{base}/boq", eng, json={"design_id": C["design"],
                                                       "parameters": BOQ})
        R.call("PUT", f"{base}/boq/{boq['id']}/items/EM-2", eng,
               json={"quantity": 1, "reason": "lump-sum item (synthetic)"})
        sched = R.call("POST", f"/organizations/{org.id}/rate-schedules/demonstration", h,
                       ok=(200, 201, 409))
        sid = sched.get("id") if isinstance(sched, dict) else None
        if not sid:
            sid = next(s["id"] for s in R.call("GET", f"/organizations/{org.id}/rate-schedules",
                                               h) if s.get("status") == "demonstration")
        e = R.call("POST", f"{base}/cost-estimates", eng, json={
            "boq_id": boq["id"], "region": "Kanniyakumari (demo)", "parameters": LIFE,
            "mappings": {k: {"rate": {"schedule_id": sid, "code": c}}
                         for k, c in DEMO_MAP.items()}})
        C["boq"], C["estimate"] = boq["id"], e["id"]
    R.step("estimate construction cost", cost)
    R.step("hydrological scenarios", lambda: R.call("POST", f"{base}/scenarios/run", h, json={
        "water_storage_result_id": C["wse"]["id"], "runoff_result_id": C["runoff"]["id"]}))
    R.step("optimize budget", lambda: R.call("POST", f"{base}/portfolio/optimize", h, json={
        "budget": {"value": 5_000_000, "source": "demonstration allocation (synthetic)"},
        "allow_demonstration_costs": True,
        # demonstration only: sites awaiting investigation may be compared
        "allowed_feasibility": ["recommended_for_field_verification", "conditionally_suitable",
                                "further_investigation_required"],
        "villages": {"Demo village A": {"households": 140, "source": SYN}},
        "service_areas": {dam: {"villages": ["Demo village A"], "source": SYN}}}))
    R.step("execution plan", lambda: R.call("POST", f"{base}/execution-plans", eng, json={
        "design_id": C["design"], "start_date": "2027-01-04", "parameters": EXEC,
        "budget_stages": [{"stage": 1, "amount": 100000, "planned_release_date":
                           "2027-01-04", "source": SYN}]}))

    def documents():
        for name, folder, txt in (
                ("Site inspection note (synthetic).txt", "03",
                 b"DEMONSTRATION: synthetic field inspection note for the check dam site."),
                ("Panchayat resolution (synthetic).txt", "09",
                 b"DEMONSTRATION: synthetic panchayat resolution text, not a real record.")):
            R.call("POST", f"{base}/documents", eng, files={"file": (name, txt)},
                   data={"title": name, "folder_code": folder})
    R.step("organize documents", documents)
    R.step("open permission cases", lambda: R.call(
        "POST", f"{base}/permit-cases/from-checklist", eng, json={"candidate_ids": [dam]}))
    R.step("draft permission letter", lambda: R.call("POST", f"{base}/letters", eng, json={
        "letter_type": "technical_review_request", "language": "en",
        "candidate_id": dam, "inputs": {"sender_designation": "Assistant Engineer (demo)",
                                             "recipient_designation":
                                             "Executive Engineer (demo)"}}))
    R.step("generate preliminary DPR", lambda: C.__setitem__("dpr", R.call(
        "POST", f"{base}/dpr", eng, json={
            "scope": "site", "candidate_site_id": dam,
            "inputs": {"objectives": {"items": ["Demonstrate the JALNIVA workflow on "
                                                "synthetic data"], "source": SYN}}})))
    R.step("export DPR (PDF)", lambda: R.call("GET", f"{base}/dpr/{C['dpr']['id']}/export.pdf",
                                              h))
    R.step("export DPR (DOCX)", lambda: R.call(
        "GET", f"{base}/dpr/{C['dpr']['id']}/export.docx", h))
    del rev
    return R


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--reset", action="store_true", help="delete the demo project first")
    ap.add_argument("--report", help="write the step report as JSON here")
    args = ap.parse_args(argv)
    password = os.environ.get("JALNIVA_DEMO_PASSWORD")
    if not password or len(password) < 12:
        print("Set JALNIVA_DEMO_PASSWORD (12+ characters) for the demo accounts",
              file=sys.stderr)
        return 2
    from app.main import create_app
    with _session_factory()() as db:
        org, _ = ensure_users(db, password)
        old = db.scalar(select(Project).where(Project.code == CODE,
                                              Project.organization_id == org.id))
        if old is not None:
            if not args.reset:
                print(f"Demo project {CODE} exists; use --reset to rebuild it", file=sys.stderr)
                return 1
            db.delete(old)
            db.commit()
        org_id = org.id
    with _session_factory()() as db:
        org = db.get(Organization, org_id)
        with TestClient(create_app()) as api, tempfile.TemporaryDirectory() as tmp:
            run = build(api, org, password, Path(tmp))
    ok = sum(s["ok"] for s in run.steps)
    report = {"project_code": CODE, "steps": run.steps, "passed": ok,
              "failed": len(run.steps) - ok,
              "accounts": [f"{k}@{DOMAIN} ({v.value})" for k, v in USERS.items()],
              "note": "All data is synthetic demonstration data."}
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2))
    for s in run.steps:
        print(f"{'OK  ' if s['ok'] else 'FAIL'} {s['seconds']:6.2f}s  {s['step']}"
              + ("" if s["ok"] else f"\n      {s['error']}"))
    print(f"{ok}/{len(run.steps)} steps succeeded")
    return 0 if ok == len(run.steps) else 3


if __name__ == "__main__":
    sys.exit(main())
