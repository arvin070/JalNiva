"""M17 land ownership. All parcels, categories and owner names are SYNTHETIC."""

import json

import pytest
from pyproj import Transformer
from sqlalchemy import select

from app.land import analysis as land
from app.models.auth import AuditLog, Role

A = "/api/v1"
X0, Y0, RES = 765000.0, 910000.0, 30.0


def ll(row, col):
    return Transformer.from_crs(32643, 4326, always_xy=True).transform(
        X0 + (col + 0.5) * RES, Y0 - (row + 0.5) * RES)


def test_classification_uses_records_only():
    m = {"Poramboke (synthetic)": "government", "Patta (synthetic)": "private"}
    assert land.classify("Poramboke (synthetic)", False, m) == "government"
    assert land.classify("Something else", False, m) == "unknown"  # never guessed
    assert land.classify(None, False, m) == "unknown"
    assert land.classify("Patta (synthetic)", True, m) == "disputed"


@pytest.fixture
def env(make, api, tmp_path):
    from app.ingest import synthetic
    org = make.org()
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, admin, code="KK-LAND")["id"]
    users = {r: make.user(org, r) for r in (Role.DISTRICT_OFFICER, Role.GIS_ANALYST,
                                            Role.FIELD_SURVEYOR)}
    for u, r in ((users[Role.GIS_ANALYST], "gis_analyst"),
                 (users[Role.FIELD_SURVEYOR], "field_surveyor")):
        api.post(f"{A}/projects/{pid}/members", headers=admin,
                 json={"user_id": str(u.id), "role": r})

    def upload(kind, slug, path, **form):
        ds = api.post(f"{A}/datasets", headers=admin, json={
            "project_id": pid, "slug": slug, "name": slug, "kind": kind,
            "source_name": "Synthetic fixture", "is_demo": True}).json()
        with open(path, "rb") as fh:
            r = api.post(f"{A}/datasets/{ds['id']}/upload", headers=admin,
                         files={"file": (path.name, fh)}, data=form)
        assert r.status_code == 201, r.text
        return ds, r.json()["version"]

    _, dem = upload("dem", "valley", synthetic.valley_dem(tmp_path / "synthetic_v.tif"))
    sq = lambda r0, c0, r1, c1: [[list(ll(r0, c0)), list(ll(r0, c1)), list(ll(r1, c1)),  # noqa
                                  list(ll(r1, c0)), list(ll(r0, c0))]]
    parcels = [("101", "Poramboke (synthetic)", "no", "Synthetic Panchayat", sq(95, 55, 105, 65)),
               ("102", "Patta (synthetic)", "no", "Synthetic Owner A", sq(80, 50, 95, 70)),
               ("103", "Patta (synthetic)", "yes", "Synthetic Owner B", sq(40, 20, 50, 30)),
               ("104", "Unlisted class (synthetic)", "no", "Synthetic Owner C",
                sq(60, 90, 70, 100))]
    path = tmp_path / "synthetic_cadastre.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": g},
         "properties": {"sno": s, "sub": "1A", "vill": "Synthetic Village", "tk": "Synthetic Taluk",
                        "dist": "Kanniyakumari", "cls": "dry (synthetic)", "own": cat,
                        "dispute": d, "owner": name}}
        for s, cat, d, name, g in parcels]}))
    cds, cv = upload("cadastral", "cadastre", path,
                     authorization_reference="Synthetic test authorisation SYN/LAND/01")
    r = api.post(f"{A}/datasets/{cds['id']}/versions/{cv['id']}/load", headers=admin, json={
        "target": "land_parcels",
        "parcel_fields": {"survey_number": "sno", "subdivision": "sub", "village": "vill",
                          "taluk": "tk", "district": "dist", "land_classification": "cls",
                          "ownership_category": "own", "disputed": "dispute"},
        "category_map": {"Poramboke (synthetic)": "government",
                         "Patta (synthetic)": "private"},
        "owner_fields": ["owner"]})
    assert r.status_code == 200, r.text
    load = r.json()
    flow = api.post(f"{A}/projects/{pid}/hydrology/flow", headers=admin,
                    json={"dem_version_id": dem["id"]}).json()
    do = make.login(users[Role.DISTRICT_OFFICER])
    mk = make.candidate
    cands = {"dam": mk(pid, "check_dam", *ll(100, 60), code="CD-0001", evidence={
                 "stream_order": 2, "channel_slope_pct": 3.0, "upstream_area_km2": 4.0}),
             "disputed": mk(pid, "check_dam", *ll(45, 25), code="CD-0002", evidence={
                 "stream_order": 2, "channel_slope_pct": 3.0, "upstream_area_km2": 4.0}),
             "none": mk(pid, "recharge_structure", *ll(20, 100), method="area", code="RS-0001")}
    return {"pid": pid, "admin": admin, "do": do, "load": load, "flow": flow, "c": cands,
            "gis": make.login(users[Role.GIS_ANALYST]),
            "fs": make.login(users[Role.FIELD_SURVEYOR])}


def test_import_classification_counts(env):
    load = env["load"]
    assert load["created"] == 4
    assert load["by_category"] == {"government": 1, "private": 1, "disputed": 1, "unknown": 1}
    assert load["unmapped_categories"] == {"Unlisted class (synthetic)": 1}


def test_personal_information_is_role_restricted(api, env, db):
    base = f"{A}/projects/{env['pid']}/land/parcels"
    assert api.get(base, headers=env["fs"]).status_code == 403
    gis = api.get(base, headers=env["gis"]).json()
    assert gis["personal_information"] == "redacted"
    assert all(f["properties"]["owner_details"]["owner"].startswith("[restricted")
               for f in gis["features"])
    officer = api.get(base, headers=env["do"]).json()
    assert officer["personal_information"] == "included"
    assert {f["properties"]["owner_details"]["owner"] for f in officer["features"]} >= {
        "Synthetic Owner A"}
    db.expire_all()
    assert db.scalar(select(AuditLog).where(AuditLog.action == "land.pii_access")) is not None
    layer = f"{A}/projects/{env['pid']}/layers/land-parcels"
    assert api.get(layer, headers=env["fs"]).status_code == 403
    assert "owner_details" not in api.get(layer, headers=env["gis"]).json()["features"][0][
        "properties"]


def test_land_analysis_and_m12_integration(api, env):
    c = env["c"]
    r = api.post(f"{A}/projects/{env['pid']}/land/analyse", headers=env["admin"], json={
        "candidate_ids": [str(x.id) for x in c.values()], "flow_job_id": env["flow"]["id"]})
    assert r.status_code == 200, r.text
    out = r.json()
    dam = out["candidates"][str(c["dam"].id)]
    assert dam["land_status"] == "mixed"  # government footprint, private land flooded
    cats = {p["ownership_category"] for p in dam["parcels"]}
    assert cats == {"government", "private"}
    priv = next(p for p in dam["parcels"] if p["ownership_category"] == "private")
    assert priv["affected_m2"].get("inundation", 0) > 0
    assert "private_land_needs_consent_or_acquisition" in dam["acquisition_risk_flags"]
    assert any("Land Acquisition" in item for item in priv["checklist"])
    assert any("FMB" in item for item in priv["checklist"])
    assert "Synthetic Owner" not in json.dumps(out)  # no personal data in stored results
    d = out["candidates"][str(c["disputed"].id)]
    assert d["land_status"] == "disputed" and d["land_feasibility"] == 0.0
    n = out["candidates"][str(c["none"].id)]
    assert n["land_status"] == "unknown"
    assert "no_cadastral_coverage_or_unknown_category" in n["acquisition_risk_flags"]
    assert "satellite" not in out["note"] and "authorised records" in out["note"]

    rec = api.post(f"{A}/projects/{env['pid']}/recommendations", headers=env["admin"], json={
        "candidate_ids": [str(c["disputed"].id)]}).json()
    alt = next(a for a in rec["candidates"][str(c["disputed"].id)]["alternatives"]
               if a["structure"] == "check_dam")
    assert alt["status"] == "not_suitable"
    assert alt["rejection_explanations"][0]["id"] == "CD-6"


def test_verification_is_recorded(api, env):
    pid = env["pid"]
    pid_parcel = api.get(f"{A}/projects/{pid}/land/parcels", headers=env["gis"]).json()[
        "features"][0]["id"]
    r = api.post(f"{A}/projects/{pid}/land/parcels/{pid_parcel}/verify", headers=env["gis"],
                 json={"verification_source": "Synthetic Chitta extract for tests"})
    assert r.status_code == 200 and r.json()["properties"]["ownership_verified"] is True
