"""M24 digital model and demonstration miniatures. All inputs are SYNTHETIC."""

import io
import zipfile

import numpy as np
import trimesh

from app.physical import printable as pr
from tests.test_water_storage import env  # noqa: F401

A = "/api/v1"


def test_printable_solids_are_watertight():
    top = np.random.default_rng(1).uniform(5, 12, (20, 24))
    t = pr.heightfield_solid(top, 1.5, 1.5)
    assert t.is_watertight and t.is_winding_consistent and t.volume > 0
    m = np.zeros((6, 6), bool)
    m[1:5, 2:4] = True
    m[3, 4] = True
    p = pr.mask_plate(m, 2.0, 8.0, 1.2, 0, 12)
    assert p.is_watertight and abs(p.volume - 9 * 4 * 1.2) < 1e-6
    b = pr.base_plinth(30, 20, 4, 8)
    c = pr.check(b, 1.0)
    assert c["printable"] and c["extent_mm"] == [46.0, 36.0, 4.0]
    thin = trimesh.creation.box((10, 10, 0.3))
    assert not pr.check(thin, 1.0)["printable"]
    broken = trimesh.creation.box((5, 5, 5))
    broken.faces = broken.faces[:-2]
    rep = pr.repair(broken)
    assert not rep["was_watertight"] and broken.is_watertight


def test_miniature_and_digital_model_api(api, env):  # noqa: F811
    pid, dam = env["pid"], str(env["dam"].id)
    api.post(f"{A}/projects/{pid}/water-storage/estimate", headers=env["h"], json={
        "flow_job_id": env["flow"]["id"], "candidate_ids": [dam, str(env["pond"].id)],
        "dem_vertical_error_m": {"value": 0.5, "source": "synthetic"}})
    base = f"{A}/projects/{pid}/physical/candidates/{dam}"
    meta = api.get(f"{base}/check", headers=env["h"], params={"radius_m": 300}).json()
    assert meta["label"].startswith("DEMONSTRATION MINIATURE")
    assert set(meta["parts"]) == {"terrain", "structure_insert", "water_plate", "display_base"}
    assert all(p["watertight"] for p in meta["parts"].values())
    assert meta["detachable_parts"] == ["structure_insert", "water_plate"]
    assert meta["fits_print_bed"] and meta["overall_extent_mm"][0] <= 180
    assert "crest_or_top_width_mm" in meta["thickened_for_printing"]  # 0.6 m at ~1:3800
    z = api.get(f"{base}/miniature.zip", headers=env["h"])
    assert z.status_code == 200
    names = set(zipfile.ZipFile(io.BytesIO(z.content)).namelist())
    assert {"terrain.stl", "assembly.3mf", "metadata.json", "README.txt", "preview.png"} <= names
    m3 = api.get(f"{base}/miniature.3mf", headers=env["h"])
    assert len(trimesh.load(trimesh.util.wrap_as_stream(m3.content),
                            file_type="3mf").geometry) == 4
    stl = api.get(f"{base}/parts/structure_insert.stl", headers=env["h"])
    assert trimesh.load(trimesh.util.wrap_as_stream(stl.content), file_type="stl").is_watertight
    pond = api.get(f"{A}/projects/{pid}/physical/candidates/{env['pond'].id}/check",
                   headers=env["h"], params={"radius_m": 120}).json()
    assert "water_plate" in pond["parts"] and pond["parts"]["terrain"]["watertight"]
    dm = api.get(f"{A}/projects/{pid}/digital-model", headers=env["h"]).json()
    site = next(s for s in dm["sites"] if s["candidate_id"] == dam)
    assert site["model"]["available"] and site["design_alternatives"]
    kinds = {e["kind"] for e in dm["timeline"]}
    assert {"design_revision", "design_review", "analysis"} <= kinds
    assert dm["timeline"] == sorted(dm["timeline"], key=lambda e: e["at"] or "")
    ms = api.post(f"{A}/projects/{pid}/digital-model/measure", headers=env["h"], json={
        "points": [[77.40, 8.19], [77.41, 8.19], [77.41, 8.20]], "closed": True}).json()
    assert 1090 < ms["segments_m"][0] < 1110 and ms["area_m2"] > 0
