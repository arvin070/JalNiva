"""M04 against PostGIS: datasets, uploads, download jobs (mocked HTTP), loading, access.

All files are SYNTHETIC fixtures from app.ingest.synthetic. Provider responses are mocked;
no request leaves the machine.
"""

import hashlib
from pathlib import Path

import httpx
import pytest

from app.ingest import http, synthetic
from app.models.auth import Role

A = "/api/v1"


@pytest.fixture
def fx(tmp_path) -> dict[str, Path]:
    return {p.name: p for p in synthetic.write_all(tmp_path / "fx")}


@pytest.fixture
def env(make, api):
    org = make.org()
    admin_h = make.login(make.user(org, Role.ADMINISTRATOR))
    project = make.project(org, admin_h, code="KK-ING")
    analyst = make.user(org, Role.GIS_ANALYST)
    surveyor = make.user(org, Role.FIELD_SURVEYOR)
    for u, r in ((analyst, "gis_analyst"), (surveyor, "field_surveyor")):
        api.post(f"{A}/projects/{project['id']}/members", headers=admin_h,
                 json={"user_id": str(u.id), "role": r})
    root_h = make.login(make.user(None, None, platform_admin=True))
    return {"pid": project["id"], "admin": admin_h, "analyst": make.login(analyst),
            "surveyor": make.login(surveyor), "root": root_h}


def dataset(api, headers, **body):
    r = api.post(f"{A}/datasets", headers=headers, json={"source_name": "Synthetic fixture",
                                                         "is_demo": True, **body})
    assert r.status_code == 201, r.text
    return r.json()


def upload(api, headers, ds_id, path: Path, **form):
    with open(path, "rb") as fh:
        return api.post(f"{A}/datasets/{ds_id}/upload", headers=headers,
                        files={"file": (path.name, fh)}, data=form)


@pytest.fixture
def mock_http(monkeypatch):
    routes: dict[str, httpx.Response] = {}
    calls: list[str] = []

    def handler(request: httpx.Request):
        calls.append(str(request.url))
        for prefix, response in routes.items():
            if str(request.url).startswith(prefix):
                return response
        return httpx.Response(404)

    monkeypatch.setattr(http, "client_factory",
                        lambda s: httpx.Client(transport=httpx.MockTransport(handler)))
    return routes, calls


def test_discovery_endpoints(api, env):
    fm = api.get(f"{A}/ingest/formats", headers=env["surveyor"]).json()
    assert fm["cadastral"]["restricted"] is True and "netcdf" in fm["dem"]["formats"]
    src = {s["id"]: s for s in api.get(f"{A}/ingest/sources", headers=env["surveyor"]).json()}
    assert {"copernicus_dem", "nasa_power", "osm_overpass", "copernicus_dataspace",
            "isro_bhuvan", "india_wris", "cgwb"} <= set(src)
    assert src["isro_bhuvan"]["status"]["state"] == "upload_only"
    area = api.get(f"{A}/ingest/study-areas", headers=env["surveyor"]).json()[0]
    assert area["key"] == "kanniyakumari" and area["is_boundary"] is False


def test_dataset_creation_permissions(api, env):
    body = {"project_id": env["pid"], "slug": "dem", "name": "DEM", "kind": "dem",
            "source_name": "Synthetic"}
    assert api.post(f"{A}/datasets", headers=env["surveyor"], json=body).status_code == 403
    assert api.post(f"{A}/datasets", headers=env["analyst"], json=body).status_code == 201
    assert api.post(f"{A}/datasets", headers=env["analyst"], json=body).status_code == 409
    shared = {**body, "project_id": None, "slug": "shared-dem"}
    assert api.post(f"{A}/datasets", headers=env["analyst"], json=shared).status_code == 403
    assert api.post(f"{A}/datasets", headers=env["root"], json=shared).status_code == 201
    assert api.post(f"{A}/datasets", headers=env["root"], json=shared).status_code == 409


@pytest.mark.parametrize(("kind", "name"), [
    ("dem", "synthetic_dem.tif"),
    ("rainfall", "synthetic_rainfall_grid.nc"),
    ("rainfall", "synthetic_rainfall.csv"),
    ("groundwater", "synthetic_groundwater.csv"),
    ("groundwater", "synthetic_wells.geojson"),
    ("drainage", "synthetic_drainage.kml"),
    ("administrative_boundary", "synthetic_admin_units_shp.zip"),
])
def test_upload_each_format_records_provenance(api, env, fx, kind, name):
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug=kind.replace("_", "-"),
                 name=name, kind=kind)
    r = upload(api, env["analyst"], ds["id"], fx[name], confidence="0.6",
               acquired_at="2024-11-01T00:00:00Z")
    assert r.status_code == 201, r.text
    v = r.json()["version"]
    assert v["version"] == 1 and v["checksum_sha256"] == hashlib.sha256(
        fx[name].read_bytes()).hexdigest()
    assert v["footprint"]["type"] == "Polygon" and v["confidence"] == 0.6
    assert "demonstration_data" in v["quality_flags"]
    assert v["lineage"]["method"] == "upload" and "gdal" in v["lineage"]["inspected_with"]
    assert "storage_uri" not in v


def test_identical_reupload_is_not_a_new_version(api, env, fx):
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="dem", name="DEM test",
                 kind="dem")
    upload(api, env["analyst"], ds["id"], fx["synthetic_dem.tif"])
    again = upload(api, env["analyst"], ds["id"], fx["synthetic_dem.tif"]).json()
    assert again["created"] is False and again["version"]["version"] == 1


def test_wrong_format_for_kind_rejected(api, env, fx):
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="dem", name="DEM test",
                 kind="dem")
    r = upload(api, env["analyst"], ds["id"], fx["synthetic_rainfall.csv"])
    assert r.status_code == 422 and "not accepted" in r.json()["error"]["message"]


def test_cadastral_requires_authorization_and_is_restricted(api, env, fx):
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="cad", name="Cadastre",
                 kind="cadastral")
    assert ds["is_restricted"] is True
    zip_path = fx["synthetic_admin_units_shp.zip"]
    assert upload(api, env["analyst"], ds["id"], zip_path).status_code == 422
    r = upload(api, env["analyst"], ds["id"], zip_path,
               authorization_reference="Test order SYN/2026/01")
    assert r.status_code == 201
    assert r.json()["version"]["metadata"]["authorization_reference"] == "Test order SYN/2026/01"
    # Field surveyors cannot see restricted records at all.
    assert api.get(f"{A}/datasets/{ds['id']}", headers=env["surveyor"]).status_code == 404


def test_file_download_with_checksum(api, env, fx):
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="dem", name="DEM test",
                 kind="dem")
    v = upload(api, env["analyst"], ds["id"], fx["synthetic_dem.tif"]).json()["version"]
    r = api.get(f"{A}/datasets/{ds['id']}/versions/{v['id']}/file", headers=env["surveyor"])
    assert r.status_code == 200 and r.content == fx["synthetic_dem.tif"].read_bytes()
    assert r.headers["x-checksum-sha256"] == v["checksum_sha256"]


def test_copernicus_dem_download_job_and_cache(api, env, fx, mock_http):
    routes, calls = mock_http
    routes["https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N08_00_E077_00"] = \
        httpx.Response(200, content=fx["synthetic_dem.tif"].read_bytes())
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="glo30", name="GLO-30",
                 kind="dem", is_demo=True)
    body = {"dataset_id": ds["id"], "source": "copernicus_dem", "product": "glo30",
            "bbox": [77.40, 8.18, 77.42, 8.20]}
    r = api.post(f"{A}/ingest/jobs", headers=env["analyst"], json=body)
    assert r.status_code == 202, r.text
    job = api.get(f"{A}/ingest/jobs/{r.json()['id']}", headers=env["analyst"]).json()
    assert job["status"] == "succeeded", job
    assert job["result"]["version"] == 1 and job["result"]["cache_hits"] == 0

    detail = api.get(f"{A}/datasets/{ds['id']}", headers=env["analyst"]).json()
    v = detail["versions"][0]
    assert v["metadata"]["tiles"] == ["Copernicus_DSM_COG_10_N08_00_E077_00_DEM"]
    assert v["lineage"]["source_urls"][0].endswith("_DEM.tif")
    assert v["units"] == "m" and v["metadata"]["vertical_datum"] == "EGM2008"

    # Second run: tile served from cache, identical output, no new version.
    again = api.post(f"{A}/ingest/jobs", headers=env["analyst"], json=body).json()
    job2 = api.get(f"{A}/ingest/jobs/{again['id']}", headers=env["analyst"]).json()
    assert job2["result"]["cache_hits"] == 1 and job2["result"]["created"] is False
    assert len(calls) == 1


def test_nasa_power_download_job_defaults_to_study_area(api, env, mock_http):
    routes, calls = mock_http
    routes["https://power.larc.nasa.gov/api/temporal/daily/point"] = httpx.Response(
        200, text="-BEGIN HEADER-\nsynthetic\n-END HEADER-\nYEAR,MO,DY,PRECTOTCORR\n"
                  "2024,10,1,12.5\n2024,10,2,-999\n2024,10,3,0.0\n")
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="power", name="POWER",
                 kind="rainfall")
    r = api.post(f"{A}/ingest/jobs", headers=env["analyst"], json={
        "dataset_id": ds["id"], "source": "nasa_power", "product": "precip_daily",
        "params": {"start": "2024-10-01", "end": "2024-10-03"}})
    job = api.get(f"{A}/ingest/jobs/{r.json()['id']}", headers=env["analyst"]).json()
    assert job["status"] == "succeeded", job
    assert job["params"]["extent_source"] == "study_area:kanniyakumari"
    assert "latitude=8.325" in calls[0] and "longitude=77.35" in calls[0]
    v = api.get(f"{A}/datasets/{ds['id']}", headers=env["analyst"]).json()["versions"][0]
    assert v["feature_count"] == 2 and "fill_values_dropped:1" in v["quality_flags"]
    assert v["metadata"]["data_nature"] == "modelled"


def test_failed_download_is_reported(api, env, mock_http):
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="osm", name="OSM",
                 kind="drainage")
    r = api.post(f"{A}/ingest/jobs", headers=env["analyst"], json={
        "dataset_id": ds["id"], "source": "osm_overpass", "product": "waterways",
        "bbox": [77.40, 8.17, 77.42, 8.19]})
    job = api.get(f"{A}/ingest/jobs/{r.json()['id']}", headers=env["analyst"]).json()
    assert job["status"] == "failed" and "HTTP 404" in job["error"]


def test_restricted_portal_cannot_download_without_allow_list(api, env):
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="gw", name="GW",
                 kind="groundwater")
    r = api.post(f"{A}/ingest/jobs", headers=env["analyst"], json={
        "dataset_id": ds["id"], "source": "cgwb", "product": "groundwater_csv",
        "params": {"url": "https://cgwb.gov.in/some.csv"}})
    assert r.status_code == 422 and r.json()["error"]["details"]["status"]["state"] == \
        "upload_only"


def test_load_drainage_and_boundaries(api, env, fx):
    ds = dataset(api, env["analyst"], project_id=env["pid"], slug="dr", name="Drainage",
                 kind="drainage")
    v = upload(api, env["analyst"], ds["id"], fx["synthetic_drainage.geojson"]).json()["version"]
    r = api.post(f"{A}/datasets/{ds['id']}/versions/{v['id']}/load", headers=env["analyst"],
                 json={"target": "drainage_lines", "name_field": "name",
                       "order_field": "order"})
    assert r.status_code == 200 and r.json()["created"] == 2, r.text
    lines = api.get(f"{A}/projects/{env['pid']}/layers/drainage-lines",
                    headers=env["surveyor"]).json()["features"]
    assert {f["properties"]["stream_order"] for f in lines} == {1, 2}
    assert all(f["properties"]["is_demo"] and f["properties"]["dataset_version_id"] == v["id"]
               for f in lines)
    assert all(f["properties"]["length_m"] > 1000 for f in lines)

    shared = dataset(api, env["root"], slug="syn-admin", name="Synthetic admin units",
                     kind="administrative_boundary")
    sv = upload(api, env["root"], shared["id"], fx["synthetic_admin_units_shp.zip"]
                ).json()["version"]
    r = api.post(f"{A}/datasets/{shared['id']}/versions/{sv['id']}/load", headers=env["root"],
                 json={"target": "administrative_boundaries", "level": "village",
                       "name_field": "unit_name", "code_field": "unit_code"})
    assert r.json()["created"] == 2
    at = api.get(f"{A}/boundaries/at", headers=env["surveyor"],
                 params={"lon": 77.41, "lat": 8.19}).json()["features"]
    assert at[0]["properties"]["code"] == "SYN-1" and at[0]["properties"]["is_demo"] is True
