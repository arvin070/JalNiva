"""M15 hazard screening. Hazard maps, terrain and rainfall here are SYNTHETIC."""

import json

import numpy as np
import pytest
from pyproj import Transformer

from app.hazards import screening as hz
from app.ingest import synthetic
from app.models.auth import Role

A = "/api/v1"
X0, Y0, RES = 765000.0, 910000.0, 30.0


def ll(row, col):
    return Transformer.from_crs(32643, 4326, always_xy=True).transform(
        X0 + (col + 0.5) * RES, Y0 - (row + 0.5) * RES)


def test_thresholds_and_overall_status():
    assert hz.up_from(30, hz.DEFAULTS["landslide_slope_deg"]) == "high"
    assert hz.up_from(5, hz.DEFAULTS["landslide_slope_deg"]) == "low"
    assert hz.down_from(1.0, hz.DEFAULTS["flood_height_above_stream_m"]) == "high"
    assert hz.down_from(10, hz.DEFAULTS["flood_height_above_stream_m"]) == "low"
    assert hz.up_from(120, hz.DEFAULTS["extreme_rainfall_mm"]) == "high"  # IMD very heavy
    base = {k: {"category": "low"} for k in hz.HAZARDS}
    assert hz.overall(base)[0] == "no_high_hazard_found_in_available_data"
    assert hz.overall({**base, "drought": {"category": "unknown"}})[0] == \
        "incomplete_unknown_hazards"
    st, unresolved, inv = hz.overall({**base, "flood": {"category": "very_high"},
                                      "drought": {"category": "unknown"}})
    assert st == "high_hazard_identified" and unresolved == ["flood", "drought"] and len(inv) == 2
    assert hz.combine([]) == "unknown"


def test_ls_factor_formula():
    ls = hz.ls_factor(np.array([100.0]), np.array([np.radians(10)]), 30)
    expected = (100 * 30 / 22.13) ** 0.4 * (np.sin(np.radians(10)) / 0.0896) ** 1.3
    assert ls[0] == pytest.approx(expected)


@pytest.fixture
def env(make, api):
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    pid = make.project(org, h, code="KK-HAZ")["id"]
    return {"pid": pid, "h": h, "make": make}


def screen(api, env, ids, **body):
    r = api.post(f"{A}/projects/{env['pid']}/hazards/screen", headers=env["h"],
                 json={"candidate_ids": ids, **body})
    assert r.status_code == 200, r.text
    return r.json()


def test_missing_data_is_unknown_never_low(api, env):
    c = env["make"].candidate(env["pid"], "check_dam", 77.41, 8.19)
    out = screen(api, env, [str(c.id)])
    h = out["candidates"][str(c.id)]
    applicable = {k: v for k, v in h["hazards"].items() if v["category"] != "not_applicable"}
    assert applicable and all(v["category"] == "unknown" for v in applicable.values())
    assert h["screening_status"] == "incomplete_unknown_hazards"
    assert set(h["unresolved_hazards"]) == set(applicable)
    assert "never 'low'" in out["rule"]


def test_screening_with_maps_terrain_and_rainfall(api, env, tmp_path):
    h_, pid = env["h"], env["pid"]

    def upload(kind, slug, path):
        ds = api.post(f"{A}/datasets", headers=h_, json={
            "project_id": pid, "slug": slug, "name": slug, "kind": kind,
            "source_name": "Synthetic fixture", "is_demo": True}).json()
        with open(path, "rb") as fh:
            return ds, api.post(f"{A}/datasets/{ds['id']}/upload", headers=h_,
                                files={"file": (path.name, fh)}).json()["version"]

    _, dem = upload("dem", "valley", synthetic.valley_dem(tmp_path / "synthetic_v.tif"))
    _, lulc = upload("lulc", "lulc", synthetic.lulc_raster(tmp_path / "synthetic_l.tif"))
    _, rain = upload("rainfall", "rain",
                     synthetic.rainfall_series_csv(tmp_path / "synthetic_r.csv"))
    # SYNTHETIC flood map: a high zone over the lower main valley, a low zone in the north;
    # together their extent (the map footprint) covers most of the DEM.
    sq = lambda r0, c0, r1, c1: [list(ll(r0, c0)), list(ll(r0, c1)), list(ll(r1, c1)),  # noqa
                                 list(ll(r1, c0)), list(ll(r0, c0))]
    fmap = tmp_path / "synthetic_flood_map.geojson"
    fmap.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"hazard": "flood", "sev": "H"},
         "geometry": {"type": "Polygon", "coordinates": [sq(80, 50, 118, 70)]}},
        {"type": "Feature", "properties": {"hazard": "flood", "sev": "L"},
         "geometry": {"type": "Polygon", "coordinates": [sq(2, 2, 10, 117)]}}]}))
    hds, hv = upload("hazard", "flood-map", fmap)
    r = api.post(f"{A}/datasets/{hds['id']}/versions/{hv['id']}/load", headers=h_, json={
        "target": "hazard_zones", "type_field": "hazard", "severity_field": "sev",
        "severity_map": {"H": "high", "L": "low"}})
    assert r.status_code == 200 and r.json()["created"] == 2, r.text
    flow = api.post(f"{A}/projects/{pid}/hydrology/flow", headers=h_,
                    json={"dem_version_id": dem["id"]}).json()
    api.post(f"{A}/projects/{pid}/rainfall/import", headers=h_,
             json={"dataset_version_id": rain["id"], "station_column": "station"})
    mk = env["make"].candidate
    in_zone = mk(pid, "check_dam", *ll(100, 60))                 # main stem, high zone
    outside = mk(pid, "recharge_structure", *ll(40, 30), method="area")  # hillslope, mapped
    out = screen(api, env, [str(in_zone.id), str(outside.id)], flow_job_id=flow["id"],
                 lulc={"version_id": lulc["id"], "class_map": {"1": "agriculture",
                                                               "2": "agriculture",
                                                               "9": "built_up"}})
    a = out["candidates"][str(in_zone.id)]["hazards"]
    assert a["flood"]["category"] in ("high", "very_high")
    assert {e["type"] for e in a["flood"]["evidence"]} == {"authorized_map", "terrain_indicator"}
    assert a["sedimentation"]["status"] == "assessed"
    assert a["downstream_exposure"]["status"] == "assessed"
    assert a["drought"]["status"] == "assessed" and a["extreme_rainfall"]["status"] == "assessed"
    assert a["coastal_salinity"]["category"] == "unknown"  # no salinity map: never low
    assert out["candidates"][str(in_zone.id)]["screening_status"] == "high_hazard_identified"
    b = out["candidates"][str(outside.id)]["hazards"]
    assert any(e["detail"].startswith("outside all mapped zones") for e in b["flood"]["evidence"])
    assert b["sedimentation"]["category"] == "not_applicable"
    assert b["downstream_exposure"]["category"] == "not_applicable"
    assert out["summary"]["coastal_salinity"]["unknown"] == 2
    got = api.get(f"{A}/projects/{pid}/hazards/{out['id']}", headers=h_).json()
    assert got["candidates"] == out["candidates"]
