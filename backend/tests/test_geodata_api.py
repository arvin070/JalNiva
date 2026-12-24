"""M03 against PostGIS: GeoJSON layers, spatial queries, isolation, versions, catalogue.

All geometries are synthetic shapes near Nagercoil, created for these tests only.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models.auth import Role
from app.models.geo import AdministrativeBoundary, Dataset, DatasetVersion

A = "/api/v1"

WATERSHED = {"type": "Polygon", "coordinates": [[
    [77.40, 8.17], [77.42, 8.17], [77.42, 8.19], [77.40, 8.19], [77.40, 8.17]]]}
SITE_IN = {"type": "Point", "coordinates": [77.41, 8.18]}
SITE_OUT = {"type": "Point", "coordinates": [77.50, 8.30]}
STREAM = {"type": "LineString", "coordinates": [[77.405, 8.17], [77.405, 8.19]]}


def feat(geometry, **props):
    return {"type": "Feature", "geometry": geometry, "properties": props}


@pytest.fixture
def setup(make, api):
    org = make.org()
    admin_h = make.login(make.user(org, Role.ADMINISTRATOR))
    project = make.project(org, admin_h, code="KK-GEO")
    analyst = make.user(org, Role.GIS_ANALYST)
    surveyor = make.user(org, Role.FIELD_SURVEYOR)
    engineer = make.user(org, Role.CIVIL_ENGINEER)
    for u, r in ((analyst, "gis_analyst"), (surveyor, "field_surveyor"),
                 (engineer, "civil_engineer")):
        assert api.post(f"{A}/projects/{project['id']}/members", headers=admin_h,
                        json={"user_id": str(u.id), "role": r}).status_code == 201
    return {"org": org, "project": project, "pid": project["id"], "admin": admin_h,
            "analyst": make.login(analyst), "surveyor": make.login(surveyor),
            "engineer": make.login(engineer)}


def post(api, s, layer, body, who="analyst", **params):
    return api.post(f"{A}/projects/{s['pid']}/layers/{layer}", json=body, headers=s[who],
                    params=params)


def test_create_and_read_watershed_with_metric_area(api, setup):
    r = post(api, setup, "watersheds", feat(WATERSHED, name="Synthetic WS-1", is_demo=True,
                                            outlet={"type": "Point",
                                                    "coordinates": [77.405, 8.17]}))
    assert r.status_code == 201, r.text
    f = r.json()["features"][0]
    assert f["geometry"]["type"] == "MultiPolygon"  # promoted
    assert 4.8e6 < f["properties"]["area_m2"] < 4.95e6  # ~2.2 km x 2.2 km in UTM 43N
    assert f["properties"]["outlet"]["type"] == "Point"

    fc = api.get(f"{A}/projects/{setup['pid']}/layers/watersheds", headers=setup["surveyor"])
    assert fc.json()["total"] == 1 and fc.json()["crs"] == "EPSG:4326"


def test_feature_collection_bulk_and_bbox(api, setup):
    body = {"type": "FeatureCollection", "features": [
        feat(SITE_IN, structure_type="check_dam"), feat(SITE_OUT, structure_type="farm_pond")]}
    assert post(api, setup, "candidate-sites", body).status_code == 201
    r = api.get(f"{A}/projects/{setup['pid']}/layers/candidate-sites",
                headers=setup["analyst"], params={"bbox": "77.39,8.16,77.43,8.20"})
    assert [f["properties"]["structure_type"] for f in r.json()["features"]] == ["check_dam"]


def test_invalid_geometry_rejected_unless_repair(api, setup):
    bowtie = {"type": "Polygon", "coordinates": [[
        [77.40, 8.17], [77.41, 8.18], [77.41, 8.17], [77.40, 8.18], [77.40, 8.17]]]}
    r = post(api, setup, "hazard-zones", feat(bowtie, hazard_type="flood"))
    assert r.status_code == 422 and "not valid" in r.json()["error"]["message"]
    assert post(api, setup, "hazard-zones", feat(bowtie, hazard_type="flood"),
                repair="true").status_code == 201


def test_wrong_geometry_type_and_unknown_property(api, setup):
    assert post(api, setup, "drainage-lines", feat(SITE_IN)).status_code == 422
    r = post(api, setup, "candidate-sites", feat(SITE_IN, structure_type="check_dam",
                                                 owner="made up"))
    assert r.status_code == 422


def test_ownership_cannot_be_marked_verified_without_source(api, setup):
    r = post(api, setup, "land-parcels", feat(WATERSHED, ownership_type="government",
                                              ownership_verified=True))
    assert r.status_code == 422
    ok = post(api, setup, "land-parcels", feat(WATERSHED, survey_number="123/4"))
    props = ok.json()["features"][0]["properties"]
    assert props["ownership_type"] == "unknown" and props["ownership_verified"] is False


def test_layer_write_permissions_by_role(api, setup):
    site = feat(SITE_IN, structure_type="check_dam")
    assert post(api, setup, "candidate-sites", site, who="surveyor").status_code == 403
    assert post(api, setup, "watersheds", feat(WATERSHED, name="x"),
                who="engineer").status_code == 403
    assert post(api, setup, "structures", feat(SITE_IN, structure_type="check_dam"),
                who="engineer").status_code == 201
    assert post(api, setup, "surveys", feat(SITE_IN, observations={"soil": "laterite"}),
                who="surveyor").status_code == 201
    assert post(api, setup, "terrain-products", feat(WATERSHED)).status_code == 422


def test_patch_and_delete_feature(api, setup):
    fid = post(api, setup, "candidate-sites", feat(SITE_IN, structure_type="check_dam")
               ).json()["features"][0]["id"]
    url = f"{A}/projects/{setup['pid']}/layers/candidate-sites/{fid}"
    r = api.patch(url, headers=setup["analyst"], json={"properties": {"status": "shortlisted"}})
    assert r.status_code == 200
    assert r.json()["properties"]["status"] == "shortlisted"
    assert r.json()["properties"]["structure_type"] == "check_dam"  # kept
    assert api.delete(url, headers=setup["analyst"]).status_code == 204
    assert api.get(url, headers=setup["analyst"]).status_code == 404


def test_survey_verification_needs_a_different_person(api, setup):
    fid = post(api, setup, "surveys", feat(SITE_IN), who="surveyor").json()["features"][0]["id"]
    url = f"{A}/projects/{setup['pid']}/layers/surveys/{fid}/verify"
    assert api.post(url, headers=setup["surveyor"]).status_code == 403  # no permission
    r = api.post(url, headers=setup["engineer"])
    assert r.status_code == 200 and r.json()["properties"]["status"] == "verified"


def test_nearby_and_intersects(api, setup):
    post(api, setup, "candidate-sites", {"type": "FeatureCollection", "features": [
        feat(SITE_IN, structure_type="check_dam"), feat(SITE_OUT, structure_type="farm_pond")]})
    r = api.get(f"{A}/projects/{setup['pid']}/spatial/nearby", headers=setup["analyst"],
                params={"lon": 77.411, "lat": 8.18, "radius_m": 500,
                        "layer": "candidate-sites"})
    feats = r.json()["features"]
    assert len(feats) == 1 and 100 < feats[0]["properties"]["distance_m"] < 115

    r = api.post(f"{A}/projects/{setup['pid']}/spatial/intersects", headers=setup["analyst"],
                 json={"geometry": WATERSHED, "layers": ["candidate-sites"]})
    assert len(r.json()["candidate-sites"]["features"]) == 1


def test_candidate_site_context(api, setup, db):
    db.add(AdministrativeBoundary(
        name="Synthetic Test Taluk", level="taluk", is_demo=True, origin="manual",
        geom=text("ST_Multi(ST_GeomFromText('POLYGON((77.3 8.1,77.5 8.1,77.5 8.3,77.3 8.3,"
                  "77.3 8.1))',4326))")))
    db.commit()
    ws = post(api, setup, "watersheds", feat(WATERSHED, name="WS")).json()["features"][0]["id"]
    post(api, setup, "drainage-lines", feat(STREAM, stream_order=2))
    post(api, setup, "hazard-zones", feat(WATERSHED, hazard_type="flood", severity="high"))
    site = post(api, setup, "candidate-sites", feat(SITE_IN, structure_type="check_dam",
                                                    watershed_id=ws)).json()["features"][0]["id"]

    r = api.get(f"{A}/projects/{setup['pid']}/candidate-sites/{site}/context",
                headers=setup["engineer"])
    assert r.status_code == 200, r.text
    c = r.json()
    assert [w["id"] for w in c["watersheds"]] == [ws]
    assert c["hazard_zones"][0]["properties"]["severity"] == "high"
    assert c["administrative_units"][0]["name"] == "Synthetic Test Taluk"
    # 0.005° of longitude at 8.18°N ≈ 551 m (geodesic)
    assert 545 < c["nearest_drainage"]["distance_m"] < 556

    at = api.get(f"{A}/boundaries/at", headers=setup["surveyor"],
                 params={"lon": 77.41, "lat": 8.18})
    assert at.json()["features"][0]["properties"]["level"] == "taluk"


def test_references_must_stay_inside_the_project(make, api, setup):
    other = make.project(setup["org"], setup["admin"], code="KK-OTHER")
    ws_other = api.post(f"{A}/projects/{other['id']}/layers/watersheds", headers=setup["admin"],
                        json=feat(WATERSHED, name="other")).json()["features"][0]["id"]
    r = post(api, setup, "candidate-sites", feat(SITE_IN, structure_type="check_dam",
                                                 watershed_id=ws_other))
    assert r.status_code == 422


def test_features_of_other_projects_are_invisible(make, api, setup):
    other = make.project(setup["org"], setup["admin"], code="KK-HIDDEN")
    fid = api.post(f"{A}/projects/{other['id']}/layers/candidate-sites", headers=setup["admin"],
                   json=feat(SITE_IN, structure_type="check_dam")).json()["features"][0]["id"]
    # Analyst is not a member of `other`.
    assert api.get(f"{A}/projects/{other['id']}/layers/candidate-sites",
                   headers=setup["analyst"]).status_code == 404
    # Nor can the feature be reached through a project they can access.
    assert api.get(f"{A}/projects/{setup['pid']}/layers/candidate-sites/{fid}",
                   headers=setup["analyst"]).status_code == 404
    r = api.get(f"{A}/projects/{setup['pid']}/spatial/nearby", headers=setup["analyst"],
                params={"lon": 77.41, "lat": 8.18, "layer": "candidate-sites"})
    assert r.json()["features"] == []


def test_database_rejects_invalid_geometry_directly(db, setup):
    with pytest.raises(IntegrityError):
        db.execute(text(
            "INSERT INTO hazard_zones (id, hazard_type, origin, is_demo, geom, created_at, "
            "updated_at) VALUES (gen_random_uuid(), 'flood', 'manual', false, ST_Multi("
            "ST_GeomFromText('POLYGON((0 0,1 1,1 0,0 1,0 0))',4326)), now(), now())"))
    db.rollback()


def test_project_versions_snapshot_checksum_and_diff(api, setup):
    base = f"{A}/projects/{setup['pid']}"
    fid = post(api, setup, "candidate-sites", feat(SITE_IN, structure_type="check_dam")
               ).json()["features"][0]["id"]
    v1 = api.post(f"{base}/versions", headers=setup["analyst"], json={"label": "Draft"})
    assert v1.status_code == 201 and v1.json()["version"] == 1
    assert v1.json()["counts"]["candidate-sites"] == 1

    api.patch(f"{base}/layers/candidate-sites/{fid}", headers=setup["analyst"],
              json={"properties": {"suitability_score": 72.5}})
    new = post(api, setup, "candidate-sites", feat(SITE_OUT, structure_type="farm_pond")
               ).json()["features"][0]["id"]
    api.post(f"{base}/versions", headers=setup["analyst"], json={"label": "Reviewed"})

    d = api.get(f"{base}/versions/1/diff/2", headers=setup["surveyor"]).json()
    assert d["layers"]["candidate-sites"]["changed"] == [fid]
    assert d["layers"]["candidate-sites"]["added"] == [new]
    full = api.get(f"{base}/versions/1", headers=setup["surveyor"]).json()
    assert full["checksum_verified"] is True
    assert api.post(f"{base}/versions", headers=setup["surveyor"],
                    json={"label": "x"}).status_code == 403


def test_dataset_catalogue_visibility(db, api, setup):
    shared = Dataset(slug="shared-dem", name="Shared DEM", kind="dem", source_name="Test")
    restricted = Dataset(slug="cadastre", name="Cadastre", kind="cadastral", source_name="Test",
                         project_id=setup["pid"], is_restricted=True)
    db.add_all([shared, restricted])
    db.flush()
    db.add(DatasetVersion(dataset_id=shared.id, version=1, units="m", confidence=0.8,
                          metadata_={"note": "synthetic"}))
    db.commit()

    analyst = api.get(f"{A}/datasets", headers=setup["analyst"],
                      params={"project_id": setup["pid"]}).json()
    assert {d["slug"] for d in analyst} == {"shared-dem", "cadastre"}
    assert analyst[0]["latest_version"] is None or "storage_uri" not in analyst[0][
        "latest_version"]
    surveyor = api.get(f"{A}/datasets", headers=setup["surveyor"],
                       params={"project_id": setup["pid"]}).json()
    assert {d["slug"] for d in surveyor} == {"shared-dem"}
    assert api.get(f"{A}/datasets/{restricted.id}", headers=setup["surveyor"]).status_code == 404
    detail = api.get(f"{A}/datasets/{shared.id}", headers=setup["surveyor"]).json()
    assert detail["versions"][0]["metadata"] == {"note": "synthetic"}
