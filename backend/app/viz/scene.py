"""M23 scene assembly: terrain + water levels + proposed structure + drainage path +
inundation boundary + affected parcels + existing structures → glTF/GLB.

Built only from stored, provenance-tracked inputs: the M21 storage estimate (DEM, flow
model, reviewed design depth), the M20 design revision, land parcels and structures.
"""

import json
import struct
import uuid
from types import SimpleNamespace
from typing import Any

import numpy as np
import trimesh
from geoalchemy2.shape import to_shape
from shapely.geometry import box as sbox
from sqlalchemy import select
from sqlalchemy.orm import Session
from trimesh.exchange import gltf

from app.core.exceptions import NotFoundError, ValidationAppError
from app.ingest.storage import ObjectStore
from app.models.design import DesignRecord, DesignRevision
from app.models.geo import CandidateSite, DatasetVersion, LandParcel, Structure
from app.models.hydro import AnalysisResult
from app.processing import hydrology as hy
from app.processing.candidates_job import Grid, _job, _products
from app.siting import footprints as fp
from app.viz import meshes as mz
from app.water_storage import engine as ws

LABEL = "CONCEPTUAL VISUALISATION — not survey, design or construction geometry"
Y_UP = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], float)
MAX_SIDE = 180  # terrain vertices per side after decimation
WATER_FILLS = (0.25, 0.5, 0.75, 1.0)


def _m21_row(db, project_id, candidate_id, result_id):
    q = select(AnalysisResult).where(AnalysisResult.project_id == project_id,
                                     AnalysisResult.kind == "water_storage")
    if result_id:
        q = q.where(AnalysisResult.id == result_id)
    for r in db.scalars(q.order_by(AnalysisResult.created_at.desc()).limit(20)):
        row = r.result["candidates"].get(str(candidate_id))
        if row and row["status"] == "estimated":
            return r, row
    raise NotFoundError("No M21 storage estimate for this candidate; run /water-storage/estimate")


def site_context(db: Session, store: ObjectStore, project_id, candidate_id: uuid.UUID,
                 result_id: uuid.UUID | None = None, radius_m: float = 600.0,
                 design_id: uuid.UUID | None = None) -> SimpleNamespace:
    """Everything a site model needs, from stored inputs. `design_id` swaps in an
    alternative design of the same group (structure only; water levels stay those of
    the M21 estimate's reviewed design)."""
    c = db.get(CandidateSite, candidate_id)
    if c is None or c.project_id != project_id:
        raise NotFoundError("Candidate not found in this project")
    res, row = _m21_row(db, project_id, candidate_id, result_id)
    rec = db.get(DesignRecord, uuid.UUID(row["design"]["design_id"]))
    rev_no = row["design"]["revision"]
    if design_id and design_id != rec.id:
        alt = db.get(DesignRecord, design_id)
        if alt is None or alt.alternative_group != rec.alternative_group:
            raise ValidationAppError("design_id must be an alternative of the estimated design")
        rec, rev_no = alt, alt.current_revision
    rev = db.scalar(select(DesignRevision).where(
        DesignRevision.record_id == rec.id, DesignRevision.revision == rev_no))
    dv = db.get(DatasetVersion, uuid.UUID(res.result["terrain"]["dem_version_id"]))
    dem = Grid(store.resolve(dv.storage_uri))
    flow = _job(db, project_id, uuid.UUID(res.result["flow_job_id"]), "flow")
    f = _products(db, flow.id)
    model = hy.load_flow(store.resolve(f["flow_direction"].raster_uri),
                         store.resolve(f["flow_accumulation"].raster_uri),
                         store.resolve(dv.storage_uri))
    down = hy.downstream_index(model)
    pt = to_shape(c.geom)
    to_m = fp.to_m(dem.crs)
    sx, sy = to_m(pt).x, to_m(pt).y
    rc = dem.rc(sx, sy)
    if rc is None:
        raise ValidationAppError("Site outside the DEM")
    r0c, c0c = rc
    k = int(radius_m // dem.res)
    r0, c0 = max(0, r0c - k), max(0, c0c - k)
    r1, c1 = min(dem.a.shape[0], r0c + k + 1), min(dem.a.shape[1], c0c + k + 1)
    flat = r0c * model.shape[1] + c0c
    dn = int(down.ravel()[flat])
    angle = 0.0
    if dn >= 0:
        dr, dc = divmod(dn, model.shape[1])
        angle = float(np.arctan2(-(dr - r0c), dc - c0c))  # rows grow southward
    return SimpleNamespace(
        c=c, res=res, row=row, rec=rec, rev=rev,
        v={k: i["value"] for k, i in rev.inputs.items()}, dv=dv, dem=dem, model=model,
        down=down, pt=pt, to_m=to_m, sx=sx, sy=sy, r0c=r0c, c0c=c0c, r0=r0, c0=c0, r1=r1,
        c1=c1, win=dem.a[r0:r1, c0:c1], bed=float(dem.a[r0c, c0c]), flat=flat, angle=angle,
        xs=(np.arange(c0, c1) + 0.5) * dem.res + dem.tr.c - sx,
        ys=dem.tr.f - (np.arange(r0, r1) + 0.5) * dem.res - sy,
        h=float(row["design"]["depth_above_bed_m"]))


def build(db: Session, store: ObjectStore, project_id, candidate_id: uuid.UUID,
          result_id: uuid.UUID | None = None, radius_m: float = 600.0,
          vertical_exaggeration: float = 1.0, design_id: uuid.UUID | None = None
          ) -> tuple[trimesh.Scene, dict[str, Any]]:
    s = site_context(db, store, project_id, candidate_id, result_id, radius_m, design_id)
    c, res, row, rec, rev, v, dv, dem = s.c, s.res, s.row, s.rec, s.rev, s.v, s.dv, s.dem
    model, down, pt, to_m, sx, sy = s.model, s.down, s.pt, s.to_m, s.sx, s.sy
    r0c, c0c, r0, c0, r1, c1, win, bed = s.r0c, s.c0c, s.r0, s.c0, s.r1, s.c1, s.win, s.bed
    flat, angle, xs, ys = s.flat, s.angle, s.xs, s.ys
    ve = float(vertical_exaggeration)
    step = max(1, int(np.ceil(max(win.shape) / MAX_SIDE)))
    zloc = (win - bed) * ve
    scene = trimesh.Scene()
    layers: list[dict[str, Any]] = []

    def add(name, mesh, layer, group, **meta):
        if mesh is None:
            return
        scene.add_geometry(mesh, node_name=name, geom_name=name,
                           metadata={"layer": layer, "group": group, "conceptual": True, **meta})
        layers.append({"node": name, "layer": layer, "group": group, **meta})

    add("terrain", mz.terrain(zloc[::step, ::step], xs[::step], ys[::step]), "terrain",
        "before", resolution_m=dem.res * step, source_dem_version_id=str(dv.id))

    h = float(row["design"]["depth_above_bed_m"])
    st = c.structure_type
    levels = []
    if st == "farm_pond" and {"top_length_m", "top_width_m", "depth_m",
                              "side_slope_h_per_v"} <= v.keys():
        shell, _ = mz.pond(v["top_length_m"], v["top_width_m"], v["depth_m"] * ve,
                           v["side_slope_h_per_v"] / ve, 0.0)
        add("structure", shell, "proposed_structure", "after", structure_type=st,
            design_id=str(rec.id), design_revision=rev.revision)
        for fill in WATER_FILLS:
            add(f"water_{int(fill * 100)}", mz.pond_water(
                v["top_length_m"], v["top_width_m"], v["depth_m"] * ve,
                v["side_slope_h_per_v"] / ve, 0.0, fill), "water_surface", "after",
                fill_fraction=fill, level_above_bed_m=round(v["depth_m"] * fill, 3))
            levels.append(round(v["depth_m"] * fill, 3))
    else:
        if st == "check_dam" and {"crest_width_m", "weir_height_m", "crest_length_m"} <= v.keys():
            mesh = mz.trapezoid_embankment(v["crest_width_m"], v["weir_height_m"] * ve,
                                           v.get("upstream_slope_h_per_v", 0) / ve,
                                           v.get("downstream_slope_h_per_v", 0) / ve,
                                           v["crest_length_m"], 0.0, angle)
        elif st == "percolation_tank" and {"top_width_m", "embankment_height_m",
                                           "embankment_length_m"} <= v.keys():
            mesh = mz.trapezoid_embankment(v["top_width_m"], v["embankment_height_m"] * ve,
                                           v.get("upstream_slope_h_per_v", 2) / ve,
                                           v.get("downstream_slope_h_per_v", 2) / ve,
                                           v["embankment_length_m"], 0.0, angle)
        else:
            mesh = None
        add("structure", mesh, "proposed_structure", "after", structure_type=st,
            design_id=str(rec.id), design_revision=rev.revision)
        up = hy.label_basins(model, [flat], down) == 1
        upw = up[r0:r1, c0:c1]
        site = (r0c - r0, c0c - c0)
        cell = dem.res * dem.res
        full = None
        for fill in WATER_FILLS:
            lvl = bed + h * fill
            m = ws.at_level(win, upw, site, lvl, cell)["mask"]
            add(f"water_{int(fill * 100)}", mz.water(m, xs, ys, (lvl - bed) * ve, dem.res),
                "water_surface", "after", fill_fraction=fill, level_above_bed_m=round(h * fill, 3))
            levels.append(round(h * fill, 3))
            full = m if fill == 1.0 else full
        if full is not None and full.any():
            from rasterio.features import shapes
            from shapely.geometry import shape
            from shapely.ops import unary_union
            polys = unary_union([shape(g) for g, val in shapes(
                full.astype("uint8"), mask=full,
                transform=_local_transform(xs, ys, dem.res)) if val])
            for i, ring in enumerate(_rings(polys)):
                pts = np.array([(x, y, h * ve) for x, y in ring.coords])
                add(f"inundation_boundary_{i}", mz.ribbon(pts, max(1.0, dem.res / 8),
                                                         mz.BOUNDARY_RGBA),
                    "inundation_boundary", "after", level_above_bed_m=h)

    # drainage path: downstream trace + main upstream stem (max accumulation)
    path = _trace(model, down, flat, r0, r1, c0, c1)
    if len(path) > 1:
        pts = np.array([(xs[cc - c0], ys[rr - r0], (dem.a[rr, cc] - bed) * ve)
                        for rr, cc in path])
        add("drainage_path", mz.ribbon(pts, max(2.0, dem.res / 4), mz.DRAIN_RGBA),
            "drainage_path", "before", source="flow model (D8)")

    # parcels and existing structures inside the window
    win_box = sbox(sx + xs.min(), sy + ys.min(), sx + xs.max(), sy + ys.max())
    for p in db.scalars(select(LandParcel).where(LandParcel.project_id == project_id)):
        g = to_m(to_shape(p.geom))
        if not g.intersects(win_box):
            continue
        for i, ring in enumerate(_rings(g.intersection(win_box))):
            pts = np.array([(x - sx, y - sy, (dem.at(x, y) - bed) * ve)
                            for x, y in ring.coords])
            pts[:, 2] = np.nan_to_num(pts[:, 2])
            add(f"parcel_{p.id.hex[:8]}_{i}", mz.ribbon(pts, max(1.0, dem.res / 10),
                                                         mz.PARCEL_RGBA, lift=0.5),
                "affected_land_parcel", "before", ownership_category=p.ownership_type,
                survey_number=p.survey_number)
    for s in db.scalars(select(Structure).where(
            Structure.project_id == project_id,
            Structure.lifecycle.in_(("existing", "completed", "under_construction")))):
        g = to_m(to_shape(s.geom))
        if win_box.contains(g):
            z = dem.at(g.x, g.y)
            add(f"existing_{s.id.hex[:8]}", mz.marker(g.x - sx, g.y - sy,
                                                       (z - bed) * ve if np.isfinite(z) else 0),
                "existing_structure", "before", name=s.name, structure_type=s.structure_type,
                lifecycle=s.lifecycle)

    scene.apply_transform(Y_UP)
    meta = {"label": LABEL, "candidate_code": c.candidate_code, "structure_type": st,
            "vertical_exaggeration": ve, "flow_angle_rad": round(angle, 6),
            "origin": {"lon": pt.x, "lat": pt.y, "bed_elevation_dem_m": round(bed, 3)},
            "frame": "metres from the site; glTF y-up (x east, y up, z south)",
            "water_levels_above_bed_m": levels, "layers": layers,
            "sources": {"water_storage_result_id": str(res.id), "design_id": str(rec.id),
                        "design_revision": rev.revision, "dem_version_id": str(dv.id),
                        "dem_resolution_m": dem.res, "dem_is_demo": dv.dataset.is_demo},
            "extent_m": {"x": [float(xs.min()), float(xs.max())],
                         "y": [float(ys.min()), float(ys.max())]}}
    return scene, meta


def _local_transform(xs, ys, res):
    from rasterio.transform import from_origin
    return from_origin(xs.min() - res / 2, ys.max() + res / 2, res, res)


def _rings(g):
    geoms = getattr(g, "geoms", [g])
    out = []
    for p in geoms:
        if hasattr(p, "exterior"):
            out.append(p.exterior)
    return out


def _trace(model, down, flat, r0, r1, c0, c1, max_len=400):
    """Cells from the main upstream stem through the site to the window edge downstream."""
    ncol = model.shape[1]
    dflat = down.ravel()
    acc = model.acc
    up_path, cur = [], flat
    for _ in range(max_len):
        r, c = divmod(cur, ncol)
        best, ba = None, -1.0
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                rr, cc = r + dr, c + dc
                if (dr or dc) and r0 <= rr < r1 and c0 <= cc < c1:
                    j = rr * ncol + cc
                    if dflat[j] == cur and acc[rr, cc] > ba:
                        best, ba = j, acc[rr, cc]
        if best is None:
            break
        up_path.append(best)
        cur = best
    path, cur = list(reversed(up_path)) + [flat], flat
    for _ in range(max_len):
        cur = int(dflat[cur])
        if cur < 0:
            break
        r, c = divmod(cur, ncol)
        if not (r0 <= r < r1 and c0 <= c < c1):
            break
        path.append(cur)
    return [divmod(j, ncol) for j in path]


def export_glb(scene: trimesh.Scene, meta: dict) -> bytes:
    """GLB with the conceptual label and metadata in asset.extras."""
    data = gltf.export_glb(scene)
    jlen = struct.unpack_from("<I", data, 12)[0]
    j = json.loads(data[20:20 + jlen])
    j["asset"]["extras"] = {"jalniva": meta}
    j["asset"]["copyright"] = LABEL
    body = json.dumps(j, separators=(",", ":")).encode()
    body += b" " * ((4 - len(body) % 4) % 4)
    rest = data[20 + jlen:]
    out = struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(body) + len(rest))
    return out + struct.pack("<I4s", len(body), b"JSON") + body + rest


def export_gltf(scene: trimesh.Scene, meta: dict) -> bytes:
    files = gltf.export_gltf(scene, embed_buffers=True)
    j = json.loads(files["model.gltf"])
    j["asset"]["extras"] = {"jalniva": meta}
    j["asset"]["copyright"] = LABEL
    return json.dumps(j).encode()


def cross_section(db, store, project_id, candidate_id, result_id=None, half_width_m=150.0,
                  samples=121) -> dict[str, Any]:
    """Terrain profile along the structure axis (across the flow) with the water level."""
    _, meta = build(db, store, project_id, candidate_id, result_id, radius_m=half_width_m)
    c = db.get(CandidateSite, candidate_id)
    res, row = _m21_row(db, project_id, candidate_id, result_id)
    dv = db.get(DatasetVersion, uuid.UUID(res.result["terrain"]["dem_version_id"]))
    dem = Grid(store.resolve(dv.storage_uri))
    pt = fp.to_m(dem.crs)(to_shape(c.geom))
    struct_node = next((x for x in meta["layers"] if x["layer"] == "proposed_structure"), None)
    # axis perpendicular to the flow direction at the site (D8 downstream cell)
    a = meta["flow_angle_rad"]
    ax = np.array([-np.sin(a), np.cos(a)])
    t = np.linspace(-half_width_m, half_width_m, samples)
    prof = [{"offset_m": round(float(s), 2),
             "elevation_m": round(dem.at(pt.x + ax[0] * s, pt.y + ax[1] * s), 3)}
            for s in t]
    bed = meta["origin"]["bed_elevation_dem_m"]
    return {"profile": prof, "water_level_dem_m": round(bed + row["design"]["depth_above_bed_m"],
                                                        3),
            "bed_elevation_dem_m": bed, "axis": "perpendicular to the flow at the site",
            "structure_shown": struct_node is not None, "label": LABEL,
            "dem_resolution_m": dem.res}

