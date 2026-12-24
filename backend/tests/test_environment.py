"""M16 environmental screening. Environmental layers and terrain are SYNTHETIC."""

import copy
import json

import numpy as np
import pytest
from pyproj import Transformer

from app.environment import screening as env
from app.ingest import synthetic
from app.models.auth import Role
from app.processing import hydrology as hy
from app.processing.candidates_job import Grid
from app.rules import engine
from app.siting import footprints as fp

A = "/api/v1"
X0, Y0, RES = 765000.0, 910000.0, 30.0
RULES = engine.builtin_versions("environmental_screening")["2026.1"]


def ll(row, col):
    return Transformer.from_crs(32643, 4326, always_xy=True).transform(
        X0 + (col + 0.5) * RES, Y0 - (row + 0.5) * RES)


def xy(row, col):
    return X0 + (col + 0.5) * RES, Y0 - (row + 0.5) * RES


def test_builtin_environment_rules_are_valid():
    assert env.validate_rules(RULES) == []
    bad = copy.deepcopy(RULES)
    bad["categories"]["forest"]["references"] = []
    bad["categories"]["wetland"]["action"] = "ignore"
    errs = env.validate_rules(bad)
    assert any("source reference" in e for e in errs) and any("unknown action" in e for e in errs)


def test_inundation_stays_upstream(tmp_path):
    dem_path = synthetic.valley_dem(tmp_path / "v.tif")
    dem = Grid(dem_path)
    m, _ = hy.build_flow_model(dem_path, 10**7)
    down = hy.downstream_index(m)
    r, c = 100, 60  # main stem
    up = hy.label_basins(m, [r * 120 + c], down) == 1
    g, st = fp.inundation(dem, *xy(r, c), 2.0, up)
    assert st["assessed"] and st["area_m2"] > 0 and st["volume_m3"] > 0
    rows = np.nonzero(up & (dem.a <= dem.a[r, c] + 2.0))[0]
    assert rows.max() <= r  # nothing ponded below the structure
    none, st2 = fp.inundation(dem, *xy(r, c), 2.0, None)
    assert none is None and not st2["assessed"]


@pytest.fixture
def env_setup(make, api, tmp_path):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-ENV")["id"]

    def upload(kind, slug, path):
        ds = api.post(f"{A}/datasets", headers=h, json={
            "project_id": pid, "slug": slug, "name": slug, "kind": kind,
            "source_name": "Synthetic fixture", "is_demo": True}).json()
        with open(path, "rb") as fh:
            return ds, api.post(f"{A}/datasets/{ds['id']}/upload", headers=h,
                                files={"file": (path.name, fh)}).json()["version"]

    _, dem = upload("dem", "valley", synthetic.valley_dem(tmp_path / "synthetic_v.tif"))
    sq = lambda r0, c0, r1, c1: [[list(ll(r0, c0)), list(ll(r0, c1)), list(ll(r1, c1)),  # noqa
                                  list(ll(r1, c0)), list(ll(r0, c0))]]
    layer = tmp_path / "synthetic_env.geojson"
    layer.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"cat": "RF", "name": "Synthetic Reserve Forest",
                                           "status": "reserved (synthetic)"},
         "geometry": {"type": "Polygon", "coordinates": sq(85, 50, 112, 70)}},
        {"type": "Feature", "properties": {"cat": "PA", "name": "Synthetic Sanctuary",
                                           "status": "sanctuary (synthetic)"},
         "geometry": {"type": "Polygon", "coordinates": sq(20, 20, 40, 40)}},
        {"type": "Feature", "properties": {"cat": "WL", "name": "Synthetic Wetland",
                                           "status": None},
         "geometry": {"type": "Polygon", "coordinates": sq(20, 90, 30, 100)}}]}))
    eds, ev = upload("environmental", "env-layers", layer)
    r = api.post(f"{A}/datasets/{eds['id']}/versions/{ev['id']}/load", headers=h, json={
        "target": "environmental_features", "category_field": "cat", "name_field": "name",
        "legal_status_field": "status",
        "category_map": {"RF": "forest", "PA": "protected_area", "WL": "wetland"}})
    assert r.status_code == 200 and r.json()["created"] == 3, r.text
    flow = api.post(f"{A}/projects/{pid}/hydrology/flow", headers=h,
                    json={"dem_version_id": dem["id"]}).json()
    mk = make.candidate
    cands = {"forest": mk(pid, "check_dam", *ll(100, 60), code="CD-0001"),
             "sanctuary": mk(pid, "recharge_structure", *ll(30, 30), method="area",
                             code="RS-0001"),
             "wetland": mk(pid, "farm_pond", *ll(25, 88), method="area", code="FP-0001")}
    return {"pid": pid, "h": h, "flow": flow, "c": cands}


def test_environmental_screening_end_to_end(api, env_setup):
    e = env_setup
    route = {"type": "LineString", "coordinates": [list(ll(100, 75)), list(ll(100, 61))]}
    r = api.post(f"{A}/projects/{e['pid']}/environment/screen", headers=e["h"], json={
        "candidate_ids": [str(c.id) for c in e["c"].values()], "flow_job_id": e["flow"]["id"],
        "access_routes": {str(e["c"]["forest"].id): route}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert "does not issue environmental clearance" in out["disclaimer"]
    f = out["candidates"][str(e["c"]["forest"].id)]
    comps = {i["component"] for i in f["intersections"] if i["category"] == "forest"}
    assert comps >= {"footprint", "inundation", "access_route"}
    assert f["risk_score"] == 0.8 and f["blocking"] is False and f["clearance_issued"] is False
    assert f["geometries"]["inundation"]["assessed"] is True
    assert f["affected_area_m2"]["forest:inundation"] > 0
    assert any("Forest (Conservation) Act" in ref["instrument"]
               for flag in f["required_review_flags"] if flag["category"] == "forest"
               for ref in flag["references"])
    s = out["candidates"][str(e["c"]["sanctuary"].id)]
    assert s["blocking"] is True and s["risk_score"] == 1.0
    assert "BLOCKING" in s["summary"]
    w = out["candidates"][str(e["c"]["wetland"].id)]
    wl = [i for i in w["intersections"] if i["category"] == "wetland"]
    assert wl and wl[0]["relation"] == "within 50 m buffer" and w["risk_score"] == 0.25
    assert "water_body" in w["not_screened_categories"]  # no water-body layer was loaded
    assert any(flag["category"] == "missing_layers" for flag in w["required_review_flags"])

    agent = f"{A}/projects/{e['pid']}/agents/environmental-risk"
    top = api.post(agent, headers=e["h"], json={"tool": "highest_risk", "arguments": {}}).json()
    assert top["answer"][0]["candidate_code"] == "RS-0001"
    summ = api.post(agent, headers=e["h"], json={
        "tool": "summarize_candidate", "arguments": {"candidate_id": str(e["c"]["forest"].id)}}
    ).json()
    assert summ["clearance_issued"] is False and "Environmental clearance is never issued" in \
        summ["guardrails"][0]

    # M13 now has environmental risk values and excludes the blocking candidate.
    m = api.post(f"{A}/projects/{e['pid']}/mcda/run", headers=e["h"], json={
        "candidate_ids": [str(c.id) for c in e["c"].values()], "min_coverage": 0.3}).json()
    assert [x["candidate_code"] for x in m["excluded"]] == ["RS-0001"]
    assert "M16" in m["excluded"][0]["reasons"][0]
    assert any(c["criterion"] == "environmental_risk" for c in m["criteria_used"])
