"""M23 parametric meshes (trimesh). Local frame: x east, y north, z up, metres, origin at
the site; exporters convert to glTF's y-up frame. Shapes are conceptual: they show the
engineer's M20 dimensions, not construction geometry."""

import numpy as np
import trimesh
from scipy import ndimage

TERRAIN_RGBA = (176, 168, 140, 255)
WATER_RGBA = (60, 130, 200, 150)
STRUCTURE_RGBA = (150, 150, 150, 255)
DRAIN_RGBA = (30, 90, 200, 255)
BOUNDARY_RGBA = (20, 60, 160, 255)
PARCEL_RGBA = (200, 120, 40, 255)
EXISTING_RGBA = (90, 90, 90, 255)


def _colored(m: trimesh.Trimesh, rgba) -> trimesh.Trimesh:
    m.visual.face_colors = np.tile(np.array(rgba, dtype=np.uint8), (len(m.faces), 1))
    return m


def terrain(z: np.ndarray, xs: np.ndarray, ys: np.ndarray, base: float | None = None
            ) -> trimesh.Trimesh:
    """Height-field surface; NaN cells are filled with the nearest valid value."""
    zz = z.copy()
    if np.isnan(zz).any():
        idx = ndimage.distance_transform_edt(np.isnan(zz), return_distances=False,
                                             return_indices=True)
        zz = zz[tuple(idx)]
    ny, nx = zz.shape
    gx, gy = np.meshgrid(xs, ys)
    v = np.column_stack([gx.ravel(), gy.ravel(), zz.ravel()])
    i = np.arange(ny * nx).reshape(ny, nx)
    a, b, c, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, :-1].ravel(), i[1:, 1:].ravel()
    faces = np.vstack([np.column_stack([a, c, b]), np.column_stack([b, c, d])])
    # rows run north → south (ys decreasing): keep normals pointing up
    m = trimesh.Trimesh(v, faces, process=False)
    if m.face_normals[:, 2].mean() < 0:
        m.invert()
    return _colored(m, TERRAIN_RGBA)


def water(mask: np.ndarray, xs: np.ndarray, ys: np.ndarray, level: float, cell: float
          ) -> trimesh.Trimesh | None:
    """Flat surface over the flooded cells (one quad per cell, merged)."""
    rr, cc = np.nonzero(mask)
    if rr.size == 0:
        return None
    h = cell / 2
    x, y = xs[cc], ys[rr]
    v = np.concatenate([np.column_stack([x - h, y - h, np.full_like(x, level)]),
                        np.column_stack([x + h, y - h, np.full_like(x, level)]),
                        np.column_stack([x + h, y + h, np.full_like(x, level)]),
                        np.column_stack([x - h, y + h, np.full_like(x, level)])])
    n = rr.size
    k = np.arange(n)
    faces = np.vstack([np.column_stack([k, k + n, k + 2 * n]),
                       np.column_stack([k, k + 2 * n, k + 3 * n])])
    m = trimesh.Trimesh(v, faces)
    m.merge_vertices()
    return _colored(m, WATER_RGBA)


def _prism(section: list[tuple[float, float]], length: float) -> trimesh.Trimesh:
    """Extrude a convex (u, z) cross-section along local y by `length` (centred).
    Built directly (fan-triangulated caps), so no triangulation library is needed."""
    n = len(section)
    a = [(u, -length / 2, z) for u, z in section]
    b = [(u, length / 2, z) for u, z in section]
    faces = []
    for i in range(n):
        j = (i + 1) % n
        faces += [(i, j, n + j), (i, n + j, n + i)]
    for i in range(1, n - 1):
        faces += [(0, i + 1, i), (n, n + i, n + i + 1)]
    m = trimesh.Trimesh(np.array(a + b, float), np.array(faces))
    m.fix_normals()
    return m


def trapezoid_embankment(top: float, height: float, us: float, ds: float, length: float,
                         bed: float, flow_angle: float) -> trimesh.Trimesh:
    """Check dam / embankment: trapezoid in the flow direction, extruded across it.
    flow_angle: direction of flow (radians from +x)."""
    base = top + (us + ds) * height
    u0 = -us * height - top / 2
    sec = [(u0, 0), (u0 + us * height, height), (u0 + us * height + top, height),
           (u0 + base, 0)]
    m = _prism(sec, length)
    # section u-axis = flow direction; extrusion (y) = across the stream
    m.apply_transform(trimesh.transformations.rotation_matrix(flow_angle, [0, 0, 1]))
    m.apply_translation([0, 0, bed])
    return _colored(m, STRUCTURE_RGBA)


def pond(top_l: float, top_w: float, depth: float, z: float, ground: float,
         angle: float = 0.0) -> tuple[trimesh.Trimesh, dict]:
    """Excavated frustum: side walls and floor as an open shell below ground."""
    bl, bw = top_l - 2 * z * depth, top_w - 2 * z * depth
    t = [(-top_l / 2, -top_w / 2), (top_l / 2, -top_w / 2), (top_l / 2, top_w / 2),
         (-top_l / 2, top_w / 2)]
    b = [(-bl / 2, -bw / 2), (bl / 2, -bw / 2), (bl / 2, bw / 2), (-bl / 2, bw / 2)]
    v = [(x, y, ground) for x, y in t] + [(x, y, ground - depth) for x, y in b]
    f = []
    for i in range(4):
        j = (i + 1) % 4
        f += [(i, j, 4 + j), (i, 4 + j, 4 + i)]
    f += [(4, 6, 5), (4, 7, 6)]
    m = trimesh.Trimesh(np.array(v), np.array(f))
    m.fix_normals()
    m.apply_transform(trimesh.transformations.rotation_matrix(angle, [0, 0, 1]))
    return _colored(m, STRUCTURE_RGBA), {"bottom_length_m": bl, "bottom_width_m": bw}


def pond_water(top_l, top_w, depth, z, ground, fill: float, angle=0.0) -> trimesh.Trimesh:
    d = depth * fill
    lvl_l, lvl_w = top_l - 2 * z * (depth - d), top_w - 2 * z * (depth - d)
    m = trimesh.creation.box((lvl_l, lvl_w, 0.02))
    m.apply_translation([0, 0, ground - depth + d])
    m.apply_transform(trimesh.transformations.rotation_matrix(angle, [0, 0, 1]))
    return _colored(m, WATER_RGBA)


def ribbon(points: np.ndarray, width: float, rgba, lift: float = 0.3) -> trimesh.Trimesh | None:
    """Flat band along a 3D polyline (glTF lines are not reliably rendered)."""
    p = np.asarray(points, float)
    if len(p) < 2:
        return None
    d = np.diff(p[:, :2], axis=0)
    n = np.linalg.norm(d, axis=1, keepdims=True)
    n[n == 0] = 1
    perp = np.column_stack([-d[:, 1], d[:, 0]]) / n * width / 2
    perp = np.vstack([perp, perp[-1]])
    left = np.column_stack([p[:, :2] + perp, p[:, 2] + lift])
    right = np.column_stack([p[:, :2] - perp, p[:, 2] + lift])
    v = np.vstack([left, right])
    k = len(p)
    i = np.arange(k - 1)
    faces = np.vstack([np.column_stack([i, i + k, i + 1]), np.column_stack([i + 1, i + k,
                                                                            i + k + 1])])
    return _colored(trimesh.Trimesh(v, faces), rgba)


def marker(x: float, y: float, z: float, size: float = 6.0) -> trimesh.Trimesh:
    m = trimesh.creation.cylinder(radius=size / 2, height=size, sections=16)
    m.apply_translation([x, y, z + size / 2])
    return _colored(m, EXISTING_RGBA)
