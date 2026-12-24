"""M05 preprocessing: operations (unit) and jobs (API against PostGIS). SYNTHETIC data only."""

import csv
import time
from pathlib import Path

import geopandas as gpd
import pytest
import rasterio
from rasterio.crs import CRS
from shapely.geometry import LineString, Polygon, box

from app.core.exceptions import ValidationAppError
from app.ingest import synthetic
from app.models.auth import Role
from app.models.processing import ProcessingJob
from app.processing import jobs, raster_ops, vector_ops
from app.processing.quality import score_version

A = "/api/v1"


# ---- unit ------------------------------------------------------------------------------


def test_unit_factors():
    assert raster_ops.unit_factor("ft", "m") == pytest.approx(0.3048)
    assert raster_ops.unit_factor("cm", "mm") == pytest.approx(10)
    assert raster_ops.unit_factor("m", "m") == 1
    with pytest.raises(ValidationAppError):
        raster_ops.unit_factor("kg m-2 s-1", "mm")


def test_aligned_grid_snaps_to_origin():
    g = raster_ops.aligned_grid((101.0, 205.0, 159.0, 291.0), CRS.from_epsg(32643), 30)
    assert g.bounds == (90.0, 180.0, 180.0, 300.0)
    assert (g.width, g.height) == (3, 4)


def test_warp_reprojects_clips_and_scales(tmp_path):
    src = synthetic.dem_geotiff(tmp_path / "dem.tif")  # EPSG:4326, metres
    aoi = box(77.402, 8.184, 77.414, 8.196)
    out = tmp_path / "out.tif"
    res = raster_ops.warp(src, out, dst_crs=CRS.from_epsg(32643), res=30, aoi_4326=aoi,
                          scale=100.0)  # pretend m → cm to check scaling
    with rasterio.open(out) as ds:
        assert ds.crs.to_epsg() == 32643 and ds.res == (30.0, 30.0)
        assert ds.transform.c % 30 == 0 and ds.transform.f % 30 == 0  # aligned grid
        data = ds.read(1, masked=True)
    assert 4000 <= float(data.min()) and float(data.max()) <= 10000  # 40–100 m × 100
    assert res.valid_cells == res.aoi_cells or res.valid_cells > 0.95 * res.aoi_cells


def test_warp_rejects_non_overlapping_aoi(tmp_path):
    src = synthetic.dem_geotiff(tmp_path / "dem.tif")
    with pytest.raises(ValidationAppError, match="overlap"):
        raster_ops.warp(src, tmp_path / "o.tif", dst_crs=CRS.from_epsg(32643), res=30,
                        aoi_4326=box(70, 10, 71, 11))


def test_nodata_regions_and_gap_fill(tmp_path):
    src = synthetic.valley_dem(tmp_path / "v.tif", ridge=False)  # no NoData ring
    with rasterio.open(src, "r+") as ds:
        a = ds.read(1)
        a[10:14, 10:14] = -9999  # 4×4 hole
        ds.write(a, 1)
    regions, frac = raster_ops.nodata_regions(src, None)
    assert len(regions) == 1 and frac == pytest.approx(16 / 120 ** 2)
    assert raster_ops.fill_small_gaps(src, 5) == 16


def test_vector_repair_dedupe_clip():
    bow = Polygon([(77.40, 8.17), (77.41, 8.18), (77.41, 8.17), (77.40, 8.18)])
    line = LineString([(77.40, 8.17), (77.42, 8.19)])
    gdf = gpd.GeoDataFrame({"name": ["a", "b", "b", "far"]},
                           geometry=[bow, line, line, LineString([(70, 1), (70.1, 1.1)])],
                           crs=4326)
    out, rep = vector_ops.process_vector(gdf, aoi_4326=box(77.3, 8.1, 77.5, 8.3), repair=True,
                                         dedupe=True, explode=False)
    assert rep["repaired"] == 1 and rep["duplicates_removed"] == 1
    assert rep["outside_aoi_removed"] == 1 and len(out) == 2
    assert out.geometry.is_valid.all()
    with pytest.raises(ValidationAppError, match="invalid"):
        vector_ops.process_vector(gdf, aoi_4326=None, repair=False, dedupe=False,
                                  explode=False)


def test_table_dedupe_units_and_gaps(tmp_path):
    src = tmp_path / "r.csv"
    with open(src, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "station", "rain_cm"])
        for d, v in [("2024-01-01", 1), ("2024-01-01", 1), ("2024-01-02", 2),
                     ("2024-01-05", 0.5), ("2024-01-06", -1)]:
            w.writerow([d, "S1", v])
    rep = vector_ops.process_table(src, tmp_path / "o.csv",
                                   mapping={"date": "date", "value": "rain_cm"},
                                   kind="rainfall", aoi_4326=None, from_unit="cm",
                                   to_unit="mm", dedupe=True, station_col="station")
    assert rep["duplicates_removed"] == 1
    assert rep["input_rows_rejected"] == {"negative_rainfall": 1}
    s = rep["series"]["S1"]
    assert s["missing_days"] == 2 and s["gap_ranges"] == [["2024-01-03", "2024-01-04"]]
    rows = list(csv.DictReader(open(tmp_path / "o.csv")))
    assert rows[0]["rainfall_mm"] == "10.0"  # 1 cm → 10 mm


def test_quality_score_is_deterministic_and_explained():
    v = {"completeness_pct": 98.0, "source_crs": "EPSG:32643", "resolution_m": 30.0,
         "positional_accuracy_m": None, "confidence": None, "quality_flags": []}
    a, b = score_version(v, "dem"), score_version(v, "dem")
    assert a == b and 0 < a["score"] <= 100
    assert set(a["components"]) == {"completeness", "spatial_reference", "resolution",
                                    "positional_accuracy", "stated_confidence",
                                    "quality_flags"}
    worse = score_version({**v, "quality_flags": ["crs_missing"], "source_crs": None}, "dem")
    assert worse["score"] < a["score"]


# ---- API / jobs -----------------------------------------------------------------------


@pytest.fixture
def env(make, api, tmp_path):
    org = make.org()
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    project = make.project(org, admin, code="KK-PRE")
    analyst = make.user(org, Role.GIS_ANALYST)
    api.post(f"{A}/projects/{project['id']}/members", headers=admin,
             json={"user_id": str(analyst.id), "role": "gis_analyst"})
    return {"pid": project["id"], "admin": admin, "h": make.login(analyst), "org": org,
            "fx": {p.name: p for p in synthetic.write_all(tmp_path / "fx")}}


def upload(api, env, kind: str, file: Path, slug: str) -> dict:
    ds = api.post(f"{A}/datasets", headers=env["h"], json={
        "project_id": env["pid"], "slug": slug, "name": slug, "kind": kind,
        "source_name": "Synthetic fixture", "is_demo": True}).json()
    with open(file, "rb") as fh:
        r = api.post(f"{A}/datasets/{ds['id']}/upload", headers=env["h"],
                     files={"file": (file.name, fh)})
    assert r.status_code == 201, r.text
    return r.json()["version"]


def preprocess(api, env, **body) -> dict:
    r = api.post(f"{A}/projects/{env['pid']}/preprocess", headers=env["h"], json=body)
    assert r.status_code == 202, r.text
    return r.json()


def test_raster_preprocess_job_is_stored_separately_and_reproducible(api, env, settings, db):
    v = upload(api, env, "dem", env["fx"]["synthetic_dem.tif"], "dem")
    body = {"dataset_version_id": v["id"], "resolution_m": 30,
            "aoi": {"type": "bbox", "bbox": [77.402, 8.184, 77.414, 8.196]}}
    job = preprocess(api, env, **body)
    assert job["status"] == "succeeded", job["error"]
    assert job["progress"] == 1.0 and job["params_hash"] and job["software"]["gdal"]
    out = job["outputs"]
    assert out["created"] is True and out["quality"]["score"] > 0

    ds = api.get(f"{A}/datasets/{out['dataset_id']}", headers=env["h"]).json()
    assert ds["processing_level"] == "processed" and ds["is_demo"] is True
    pv = ds["versions"][0]
    assert pv["source_crs"] == "EPSG:32643" and pv["resolution_m"] == 30.0
    assert pv["lineage"]["inputs"][0]["checksum_sha256"] == v["checksum_sha256"]
    assert pv["lineage"]["operations"]["resolution_m"] == 30
    from app.models.geo import DatasetVersion
    stored = db.get(DatasetVersion, pv["id"]).storage_uri
    assert stored.startswith("processed/")  # separate from raw "objects/"

    again = preprocess(api, env, **body)
    assert again["outputs"]["created"] is False  # identical inputs → identical bytes
    assert again["params_hash"] == job["params_hash"]


def test_vector_and_table_preprocess(api, env):
    v = upload(api, env, "drainage", env["fx"]["synthetic_drainage.kml"], "drain")
    job = preprocess(api, env, dataset_version_id=v["id"], aoi={"type": "none"})
    assert job["status"] == "succeeded", job["error"]
    v2 = upload(api, env, "groundwater", env["fx"]["synthetic_groundwater.csv"], "gw")
    job2 = preprocess(api, env, dataset_version_id=v2["id"], station_column="well_id",
                      aoi={"type": "none"})
    assert job2["status"] == "succeeded", job2["error"]
    assert set(job2["outputs"]["missing_data"]["series"]) == {"SYN-W1"}  # "dry" row rejected


def test_failed_job_reports_error_and_can_be_retried(api, env, db):
    v = upload(api, env, "dem", env["fx"]["synthetic_dem.tif"], "dem")
    job = preprocess(api, env, dataset_version_id=v["id"], resolution_m=30,
                     aoi={"type": "bbox", "bbox": [70, 10, 71, 11]})
    assert job["status"] == "failed" and "overlap" in job["error"]
    # Fix the input in place (simulates a corrected parameter) and retry.
    row = db.get(ProcessingJob, job["id"])
    row.params = {**row.params, "aoi": {"type": "none"}}
    db.commit()
    r = api.post(f"{A}/projects/{env['pid']}/jobs/{job['id']}/retry", headers=env["h"])
    assert r.status_code == 202 and r.json()["status"] == "succeeded"
    assert api.post(f"{A}/projects/{env['pid']}/jobs/{job['id']}/retry",
                    headers=env["h"]).status_code == 409


def test_other_projects_data_cannot_be_used(api, env, make):
    other = make.project(env["org"], env["admin"], code="KK-OTHER")
    ds = api.post(f"{A}/datasets", headers=env["admin"], json={
        "project_id": other["id"], "slug": "other-dem", "name": "Other DEM", "kind": "dem",
        "source_name": "Synthetic"}).json()
    with open(env["fx"]["synthetic_dem.tif"], "rb") as fh:
        v = api.post(f"{A}/datasets/{ds['id']}/upload", headers=env["admin"],
                     files={"file": ("d.tif", fh)}).json()["version"]
    r = api.post(f"{A}/projects/{env['pid']}/preprocess", headers=env["h"],
                 json={"dataset_version_id": v["id"]})
    assert r.status_code == 404


def test_quality_and_missing_data_endpoints(api, env):
    v = upload(api, env, "rainfall", env["fx"]["synthetic_rainfall.csv"], "rain")
    q = api.get(f"{A}/datasets/{v['dataset_id']}/versions/{v['id']}/quality", headers=env["h"])
    assert q.status_code == 200 and "components" in q.json()
    m = api.get(f"{A}/datasets/{v['dataset_id']}/versions/{v['id']}/missing-data",
                headers=env["h"]).json()
    assert m["type"] == "series" and list(m["series"].values())[0]["missing_days"] == 0


def test_threaded_job_reports_progress(api, env, settings):
    v = upload(api, env, "dem", env["fx"]["synthetic_valley_dem_utm.tif"], "valley")
    settings.processing_mode = "thread"
    try:
        job = preprocess(api, env, dataset_version_id=v["id"], aoi={"type": "none"})
        assert job["status"] in ("queued", "running", "succeeded")
        for _ in range(100):
            job = api.get(f"{A}/projects/{env['pid']}/jobs/{job['id']}",
                          headers=env["h"]).json()
            if job["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.1)
    finally:
        settings.processing_mode = "inline"
        jobs.shutdown()
    assert job["status"] == "succeeded", job["error"]
    assert job["stage"] == "done" and job["started_at"] and job["finished_at"]
    assert [e["message"] for e in job["log"]][0] == "queued"


def test_restart_recovery_marks_interrupted_jobs(db, env, settings, db_engine):
    from sqlalchemy.orm import sessionmaker

    from app.models.project import Project
    project = db.get(Project, env["pid"])
    db.add(ProcessingJob(project_id=project.id, job_type="preprocess", status="running"))
    db.commit()
    n = jobs.recover_jobs(settings, sessionmaker(bind=db_engine, expire_on_commit=False))
    assert n == 1
    db.expire_all()
    job = db.query(ProcessingJob).filter_by(project_id=project.id).one()
    assert job.status == "failed" and "restart" in job.error

