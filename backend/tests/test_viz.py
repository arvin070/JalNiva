"""M23 3D visualisation. Terrain and designs are SYNTHETIC."""

import json
import struct

import numpy as np
import pytest
import trimesh

from app.viz import meshes as mz
from app.viz import scene as vs
from tests.test_water_storage import env  # noqa: F401

A = "/api/v1"


def test_meshes_follow_design_parameters():
    z = np.add.outer(np.linspace(5, 0, 6), np.zeros(7))
    t = mz.terrain(z, np.arange(7) * 10.0, np.arange(6)[::-1] * 10.0)
    assert len(t.faces) == 2 * 5 * 6 and t.face_normals[:, 2].min() > 0
    dam = mz.trapezoid_embankment(0.6, 1.5, 0.0, 0.5, 10.0, 0.0, 0.0)
    assert dam.is_watertight
    assert dam.volume == pytest.approx((0.6 + 1.35) / 2 * 1.5 * 10.0, rel=1e-6)  # = M20
    ext = dam.bounds[1] - dam.bounds[0]
    assert ext[1] == pytest.approx(10.0) and ext[2] == pytest.approx(1.5)
    rot = mz.trapezoid_embankment(0.6, 1.5, 0.0, 0.5, 10.0, 0.0, np.pi / 2)
    assert (rot.bounds[1] - rot.bounds[0])[0] == pytest.approx(10.0)  # turned with flow
    shell, dims = mz.pond(20, 15, 3, 1.5, 0.0)
    assert dims == {"bottom_length_m": 11, "bottom_width_m": 6}
    assert shell.bounds[0][2] == pytest.approx(-3)
    mask = np.zeros((3, 3), bool)
    mask[1, 1:] = True
    w = mz.water(mask, np.arange(3) * 30.0, np.arange(3)[::-1] * 30.0, 2.0, 30.0)
    assert w.area == pytest.approx(2 * 900) and np.allclose(w.vertices[:, 2], 2.0)
    assert mz.ribbon(np.array([[0, 0, 0], [10, 0, 0]]), 2, mz.DRAIN_RGBA).area == \
        pytest.approx(20)


def test_glb_carries_conceptual_label():
    s = trimesh.Scene()
    s.add_geometry(trimesh.creation.box((1, 1, 1)), node_name="terrain",
                   metadata={"layer": "terrain"})
    data = vs.export_glb(s, {"label": vs.LABEL})
    assert data[:4] == b"glTF" and struct.unpack_from("<I", data, 8)[0] == len(data)
    j = json.loads(data[20:20 + struct.unpack_from("<I", data, 12)[0]])
    assert j["asset"]["extras"]["jalniva"]["label"].startswith("CONCEPTUAL")
    assert trimesh.load(trimesh.util.wrap_as_stream(data), file_type="glb").geometry


def test_scene_api(api, env):  # noqa: F811
    pid, dam = env["pid"], str(env["dam"].id)
    est = api.post(f"{A}/projects/{pid}/water-storage/estimate", headers=env["h"], json={
        "flow_job_id": env["flow"]["id"], "candidate_ids": [dam, str(env["pond"].id)],
        "dem_vertical_error_m": {"value": 0.5, "source": "synthetic"}})
    assert est.status_code == 200, est.text
    base = f"{A}/projects/{pid}/viz/candidates/{dam}"
    m = api.get(f"{base}/manifest", headers=env["h"]).json()
    layers = {x["layer"] for x in m["layers"]}
    assert {"terrain", "proposed_structure", "water_surface", "drainage_path",
            "inundation_boundary", "affected_land_parcel"} <= layers
    assert m["water_levels_above_bed_m"] == [0.375, 0.75, 1.125, 1.5]
    assert m["label"].startswith("CONCEPTUAL") and m["sources"]["dem_is_demo"]
    g = api.get(f"{base}/model.glb", headers=env["h"])
    assert g.status_code == 200 and g.content[:4] == b"glTF"
    loaded = trimesh.load(trimesh.util.wrap_as_stream(g.content), file_type="glb")
    assert "structure" in loaded.geometry
    gl = api.get(f"{base}/model.gltf", headers=env["h"]).json()
    assert gl["asset"]["extras"]["jalniva"]["candidate_code"] == "CD-0001"
    xs = api.get(f"{base}/cross-section", headers=env["h"]).json()
    mid = xs["profile"][len(xs["profile"]) // 2]["elevation_m"]
    assert xs["profile"][0]["elevation_m"] > mid  # valley: banks higher than bed
    pond = api.get(f"{A}/projects/{pid}/viz/candidates/{env['pond'].id}/manifest",
                   headers=env["h"]).json()
    assert pond["water_levels_above_bed_m"] == [0.75, 1.5, 2.25, 3.0]
    r = api.get(f"{base}/render.png", headers=env["h"])
    assert r.status_code in (200, 503)
