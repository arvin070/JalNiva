"""M24 demonstration miniature of a site: terrain block, detachable structure insert,
detachable water-level plate and a display base, scaled to millimetres.

DEMONSTRATION MINIATURES ONLY. Thin structures may be thickened to print; any such
change is recorded in the metadata and printed on the README.
"""

import io
import json
import zipfile
from datetime import UTC, datetime
from typing import Any

import numpy as np
import trimesh
from PIL import Image, ImageDraw
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.ingest.storage import ObjectStore
from app.physical import printable as pr
from app.viz import scene as vs
from app.water_storage import engine as ws

MAX_SIDE = 160


def _resample(a: np.ndarray, step: int) -> np.ndarray:
    a = a.copy()
    if np.isnan(a).any():
        from scipy import ndimage
        idx = ndimage.distance_transform_edt(np.isnan(a), return_distances=False,
                                             return_indices=True)
        a = a[tuple(idx)]
    return a[::step, ::step]


def build(db: Session, store: ObjectStore, project_id, candidate_id, p: dict[str, Any]
          ) -> dict[str, Any]:
    s = vs.site_context(db, store, project_id, candidate_id, p.get("result_id"),
                        p.get("radius_m", 300.0), p.get("design_id"))
    ve = float(p.get("vertical_exaggeration", 3.0))
    base_mm = float(p.get("base_thickness_mm", 5.0))
    min_feat = float(p.get("min_feature_mm", 1.0))
    clearance = float(p.get("clearance_mm", 0.3))
    plate_t = float(p.get("water_plate_mm", 1.2))
    bed_limit = p.get("print_bed_mm", [220.0, 220.0, 250.0])
    step = max(1, int(np.ceil(max(s.win.shape) / MAX_SIDE)))
    z = _resample(s.win, step)
    ny, nx = z.shape
    span_m = (max(nx, ny) - 1) * s.dem.res * step
    if p.get("scale_denominator"):
        scale = float(p["scale_denominator"])
    else:  # fit the longer side to the target width
        scale = span_m * 1000 / float(p.get("target_width_mm", 160.0))
    mm = 1000.0 / scale  # mm per metre (horizontal)
    dx = s.dem.res * step * mm
    zmin = float(np.nanmin(z))
    top = (z - zmin) * mm * ve + base_mm
    bed_mm = (s.bed - zmin) * mm * ve + base_mm
    # local metres of each vertex (row 0 = north), relative to the site
    xs, ys = s.xs[::step], s.ys[::step]
    gx, gy = np.meshgrid(xs, ys)
    a = s.angle
    along = gx * np.cos(a) + gy * np.sin(a)      # in the flow direction
    across = -gx * np.sin(a) + gy * np.cos(a)
    st, v = s.c.structure_type, s.v
    parts: dict[str, trimesh.Trimesh] = {}
    notes: list[str] = []
    thickened = {}

    if st in ("check_dam", "percolation_tank"):
        if st == "check_dam":
            tw, hh, us, ds, ln = (v.get("crest_width_m"), v.get("weir_height_m"),
                                  v.get("upstream_slope_h_per_v", 0),
                                  v.get("downstream_slope_h_per_v", 0), v.get("crest_length_m"))
        else:
            tw, hh, us, ds, ln = (v.get("top_width_m"), v.get("embankment_height_m"),
                                  v.get("upstream_slope_h_per_v", 2),
                                  v.get("downstream_slope_h_per_v", 2),
                                  v.get("embankment_length_m"))
        if None in (tw, hh, ln):
            raise ValidationAppError("The reviewed design lacks structure dimensions")
        base_w = tw + (us + ds) * hh
        # slot in the terrain for the detachable insert
        slot = (np.abs(along) <= base_w / 2 + clearance / mm) & \
               (np.abs(across) <= ln / 2 + clearance / mm)
        top[slot] = np.minimum(top[slot], bed_mm)
        tw_mm, ln_mm, h_mm = tw * mm, ln * mm, hh * mm * ve
        if tw_mm < min_feat:
            thickened["crest_or_top_width_mm"] = [round(tw_mm, 3), min_feat]
            tw_mm = min_feat
        ins = vs.mz.trapezoid_embankment(tw_mm - clearance, h_mm, us * mm / (mm * ve),
                                         ds * mm / (mm * ve), ln_mm - 2 * clearance, 0.0, a)
        # place at the site position in the print frame
        sx_mm = (0 - xs[0]) * mm
        sy_mm = (0 - ys[-1]) * mm
        ins.apply_translation([sx_mm, sy_mm, bed_mm])
        parts["structure_insert"] = ins
        # water plate over the full-supply area (minus the structure slot)
        up = vs.hy.label_basins(s.model, [s.flat], s.down) == 1
        upw = up[s.r0:s.r1, s.c0:s.c1]
        mask = ws.at_level(s.win, upw, (s.r0c - s.r0, s.c0c - s.c0), s.bed + s.h,
                           s.dem.res ** 2)["mask"][::step, ::step] & ~slot
        lvl_mm = bed_mm + s.h * mm * ve
        if mask.any():
            top[mask] = np.minimum(top[mask], lvl_mm - plate_t - clearance)
            plate = pr.mask_plate(mask, dx, lvl_mm, plate_t, -dx / 2, (ny - 1) * dx + dx / 2)
            if plate is not None:
                parts["water_plate"] = plate
        else:
            notes.append("Full-supply area smaller than one model cell: no water plate")
    elif st == "farm_pond":
        tl, tw, d, zz = (v.get("top_length_m"), v.get("top_width_m"), v.get("depth_m"),
                         v.get("side_slope_h_per_v"))
        if None in (tl, tw, d, zz):
            raise ValidationAppError("The reviewed design lacks pond dimensions")
        # carve the pond: depth below ground at each vertex from the frustum geometry
        ground = (s.bed - zmin) * mm * ve + base_mm
        dl = np.clip((tl / 2 - np.abs(gx)) / zz, 0, d)
        dw = np.clip((tw / 2 - np.abs(gy)) / zz, 0, d)
        depth = np.minimum(dl, dw)
        inside = depth > 0
        top[inside] = np.minimum(top[inside], ground - depth[inside] * mm * ve)
        if top.min() <= 0.5:
            raise ValidationAppError("Base too thin under the pond; raise base_thickness_mm")
        fill = s.h  # full supply = pond depth
        wl, ww = (tl - 2 * zz * (d - fill)) * mm - 2 * clearance, \
                 (tw - 2 * zz * (d - fill)) * mm - 2 * clearance
        if min(wl, ww) > min_feat:
            plate = trimesh.creation.box((wl, ww, plate_t))
            plate.apply_translation([(0 - xs[0]) * mm, (0 - ys[-1]) * mm,
                                     ground - plate_t / 2])
            parts["water_plate"] = plate
        if tl * mm < 3 or tw * mm < 3:
            notes.append(f"Pond is {tl * mm:.1f} × {tw * mm:.1f} mm at this scale: barely "
                         "visible; use a larger scale or a smaller radius")
    else:
        raise ValidationAppError(f"No miniature template for {st}")

    parts = {"terrain": pr.heightfield_solid(top, dx, dx), **parts}
    width, depth_mm = (nx - 1) * dx, (ny - 1) * dx
    margin, plinth_h = float(p.get("plinth_margin_mm", 8.0)), float(p.get("plinth_mm", 4.0))
    parts["display_base"] = pr.base_plinth(width, depth_mm, plinth_h, margin)
    report = {}
    for name, m in parts.items():
        rep = pr.repair(m)
        report[name] = {**pr.check(m, min_feat if name != "water_plate" else
                                   min(min_feat, plate_t)), "repair": rep}
    total = trimesh.util.concatenate(list(parts.values()))
    ext = total.bounds[1] - total.bounds[0]
    fits = all(e <= b for e, b in zip(ext, bed_limit, strict=False))
    meta = {
        "label": pr.LABEL, "candidate_code": s.c.candidate_code, "structure_type": st,
        "horizontal_scale": f"1:{scale:,.0f}", "scale_denominator": round(scale, 1),
        "vertical_exaggeration": ve, "mm_per_metre_horizontal": round(mm, 5),
        "terrain_cell_mm": round(dx, 3), "terrain_resolution_m": s.dem.res * step,
        "overall_extent_mm": [round(float(e), 2) for e in ext], "print_bed_mm": bed_limit,
        "fits_print_bed": fits, "parts": report,
        "detachable_parts": [k for k in parts if k in ("structure_insert", "water_plate")],
        "clearance_mm": clearance, "thickened_for_printing": thickened, "notes": notes,
        "sources": {"water_storage_result_id": str(s.res.id), "design_id": str(s.rec.id),
                    "design_revision": s.rev.revision, "dem_version_id": str(s.dv.id),
                    "dem_is_demo": s.dv.dataset.is_demo},
        "generated_at": datetime.now(UTC).isoformat()}
    if thickened:
        notes.append("Structure thickened to print (see thickened_for_printing): shape is "
                     "not to scale")
    if not fits:
        notes.append("Model is larger than the print bed: increase scale_denominator or "
                     "reduce radius_m")
    return {"parts": parts, "meta": meta, "top_mm": top, "dx": dx}


def export_3mf(parts: dict[str, trimesh.Trimesh]) -> bytes:
    scene = trimesh.Scene()
    for name, m in parts.items():
        scene.add_geometry(m, node_name=name, geom_name=name)
    return scene.export(file_type="3mf")


def preview_png(top: np.ndarray, parts: dict[str, trimesh.Trimesh], dx: float,
                meta: dict) -> bytes:
    """Top-down hillshade of the terrain part with part outlines and the label."""
    gy, gx = np.gradient(top, dx)
    shade = np.clip(0.6 + 0.4 * (-gx * 0.7 + gy * 0.7) / np.sqrt(1 + gx ** 2 + gy ** 2), 0, 1)
    img = Image.fromarray((shade * 200 + 40).astype("uint8")).convert("RGB")
    k = max(1, int(600 / max(img.size)))
    img = img.resize((img.width * k, img.height * k), Image.NEAREST)
    canvas = Image.new("RGB", (img.width + 20, img.height + 70), "white")
    canvas.paste(img, (10, 10))
    d = ImageDraw.Draw(canvas)
    ny = top.shape[0]
    for name, col in (("water_plate", (60, 130, 200)), ("structure_insert", (90, 90, 90))):
        m = parts.get(name)
        if m is None:
            continue
        b = m.bounds
        x0, x1 = 10 + b[0][0] / dx * k, 10 + b[1][0] / dx * k
        y0 = 10 + ((ny - 1) - b[1][1] / dx) * k
        y1 = 10 + ((ny - 1) - b[0][1] / dx) * k
        d.rectangle([x0, y0, x1, y1], outline=col, width=2)
    d.text((10, img.height + 18), f"{meta['label']}", fill=(150, 40, 20))
    d.text((10, img.height + 36), f"{meta['candidate_code']} · scale {meta['horizontal_scale']}"
           f" · vertical ×{meta['vertical_exaggeration']} · "
           f"{' × '.join(str(round(e)) for e in meta['overall_extent_mm'])} mm",
           fill=(40, 40, 40))
    buf = io.BytesIO()
    canvas.save(buf, "PNG")
    return buf.getvalue()


def bundle(out: dict[str, Any]) -> bytes:
    parts, meta = out["parts"], out["meta"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, m in parts.items():
            z.writestr(f"{name}.stl", m.export(file_type="stl"))
        z.writestr("assembly.3mf", export_3mf(parts))
        z.writestr("metadata.json", json.dumps(meta, indent=2))
        z.writestr("preview.png", preview_png(out["top_mm"], parts, out["dx"], meta))
        z.writestr("README.txt", "\n".join([
            meta["label"], "",
            f"Site {meta['candidate_code']} ({meta['structure_type']}); horizontal scale "
            f"{meta['horizontal_scale']}, vertical exaggeration ×{meta['vertical_exaggeration']}.",
            "Parts: " + ", ".join(parts) + ".",
            "Detachable: " + (", ".join(meta["detachable_parts"]) or "none") + ".",
            *meta["notes"],
            "Water plate: print in translucent material; it rests at the full-supply level.",
            "Not for construction, engineering or legal use."]))
    return buf.getvalue()
