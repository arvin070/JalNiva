"""M24 printable miniatures: watertight solids in millimetres for STL/3MF.

DEMONSTRATION MINIATURES ONLY — not construction specifications. Scales, vertical
exaggeration and any thickening of thin parts are recorded in the model metadata.
"""

from typing import Any

import numpy as np
import trimesh

LABEL = "DEMONSTRATION MINIATURE — not a construction specification"


def heightfield_solid(top: np.ndarray, dx: float, dy: float, bottom: float = 0.0
                      ) -> trimesh.Trimesh:
    """Closed solid: smooth top surface over a vertex grid (row 0 = north), vertical walls
    on the four edges and a flat bottom. Watertight by construction."""
    ny, nx = top.shape
    xs, ys = np.arange(nx) * dx, (ny - 1 - np.arange(ny)) * dy
    gx, gy = np.meshgrid(xs, ys)
    vt = np.column_stack([gx.ravel(), gy.ravel(), top.ravel()])
    vb = np.column_stack([gx.ravel(), gy.ravel(), np.full(top.size, bottom)])
    n = top.size
    i = np.arange(n).reshape(ny, nx)
    a, b, c, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, :-1].ravel(), i[1:, 1:].ravel()
    faces = [np.column_stack([a, c, b]), np.column_stack([b, c, d]),
             np.column_stack([a + n, b + n, c + n]), np.column_stack([b + n, d + n, c + n])]
    ring = np.concatenate([i[0, :], i[1:, -1], i[-1, -2::-1], i[-2:0:-1, 0]])
    j = np.roll(ring, -1)
    faces += [np.column_stack([ring, j, j + n]), np.column_stack([ring, j + n, ring + n])]
    m = trimesh.Trimesh(np.vstack([vt, vb]), np.vstack(faces), process=True)
    m.fix_normals()
    return m


def mask_plate(mask: np.ndarray, cell: float, z_top: float, thickness: float,
               x0: float, y_top: float) -> trimesh.Trimesh | None:
    """Uniform-thickness plate over the cells of `mask` (row 0 = north), watertight."""
    if not mask.any():
        return None
    ny, nx = mask.shape
    verts: dict[tuple[int, int, int], int] = {}
    vl, faces = [], []

    def v(cx, cy, k):
        key = (cx, cy, k)
        if key not in verts:
            verts[key] = len(vl)
            vl.append((x0 + cx * cell, y_top - cy * cell, z_top - thickness * (1 - k)))
        return verts[key]

    for r, c in zip(*np.nonzero(mask), strict=False):
        p = [(c, r), (c + 1, r), (c + 1, r + 1), (c, r + 1)]  # NW, NE, SE, SW (corners)
        t = [v(x, y, 1) for x, y in p]
        b = [v(x, y, 0) for x, y in p]
        faces += [(t[0], t[3], t[1]), (t[1], t[3], t[2]), (b[0], b[1], b[3]), (b[1], b[2], b[3])]
        for (dr, dc), (e0, e1) in (((-1, 0), (0, 1)), ((0, 1), (1, 2)), ((1, 0), (2, 3)),
                                   ((0, -1), (3, 0))):
            rr, cc = r + dr, c + dc
            if not (0 <= rr < ny and 0 <= cc < nx and mask[rr, cc]):
                faces += [(t[e0], t[e1], b[e1]), (t[e0], b[e1], b[e0])]
    m = trimesh.Trimesh(np.array(vl, float), np.array(faces), process=True)
    m.fix_normals()
    return m


def base_plinth(width: float, depth: float, height: float, margin: float) -> trimesh.Trimesh:
    m = trimesh.creation.box((width + 2 * margin, depth + 2 * margin, height))
    m.apply_translation([width / 2, depth / 2, -height / 2])
    return m


def repair(m: trimesh.Trimesh) -> dict[str, Any]:
    """Standard repair pass; returns what changed."""
    before = {"faces": len(m.faces), "watertight": bool(m.is_watertight)}
    m.merge_vertices()
    m.update_faces(m.nondegenerate_faces())
    m.update_faces(m.unique_faces())
    m.remove_unreferenced_vertices()
    trimesh.repair.fix_winding(m)
    trimesh.repair.fix_normals(m)
    if not m.is_watertight:
        trimesh.repair.fill_holes(m)
    return {"faces_before": before["faces"], "faces_after": len(m.faces),
            "was_watertight": before["watertight"]}


def check(m: trimesh.Trimesh, min_feature_mm: float) -> dict[str, Any]:
    ext = m.bounds[1] - m.bounds[0]
    out = {"watertight": bool(m.is_watertight),
           "winding_consistent": bool(m.is_winding_consistent),
           "is_volume": bool(m.is_volume),
           "volume_mm3": round(float(m.volume), 2) if m.is_volume else None,
           "extent_mm": [round(float(e), 2) for e in ext],
           "min_extent_mm": round(float(ext.min()), 3),
           "printable": False, "issues": []}
    if not out["watertight"]:
        out["issues"].append("not watertight")
    if not out["winding_consistent"]:
        out["issues"].append("inconsistent face winding")
    if out["min_extent_mm"] < min_feature_mm:
        out["issues"].append(f"thinnest dimension {out['min_extent_mm']} mm is below the "
                             f"{min_feature_mm} mm minimum feature size")
    out["printable"] = not out["issues"]
    return out
