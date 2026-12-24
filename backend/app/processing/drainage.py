"""M08 drainage network extraction and analysis (pure functions on a flow model).

- Streams: cells whose upstream area ≥ threshold.
- Segments run between nodes: sources (no upstream stream cell), confluences (≥ 2
  upstream stream cells) and outlets (flow leaves the stream network or the DEM).
- Strahler order: 1 at sources; at a confluence the order is the maximum of the incoming
  orders, plus one when two or more incoming segments share that maximum.
- Shreve magnitude: number of upstream sources.
"""

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from pyproj import Transformer
from shapely.geometry import LineString, mapping
from shapely.ops import transform, unary_union

from app.processing.hydrology import FlowModel


@dataclass
class Node:
    key: int           # flat cell index
    node_type: str     # source | confluence | outlet
    order: int = 0


@dataclass
class Segment:
    key: int
    cells: list[int]
    from_node: int                     # cell index of the start node
    to_node: int                       # cell index of the end node
    downstream: int | None = None      # segment key, if any
    upstream: list[int] = field(default_factory=list)
    order: int = 0
    shreve: int = 0


def extract(model: FlowModel, down: np.ndarray, threshold_cells: float
            ) -> tuple[list[Segment], dict[int, Node]]:
    flat_acc = model.acc.ravel()
    stream = (flat_acc >= threshold_cells) & model.valid.ravel()
    idx = np.flatnonzero(stream)
    tgt = down[idx]
    into_stream = (tgt >= 0) & stream[np.where(tgt >= 0, tgt, 0)]
    indeg = np.bincount(tgt[into_stream], minlength=flat_acc.size)

    def is_head(i: int) -> bool:
        return stream[i] and indeg[i] != 1

    nodes: dict[int, Node] = {}
    for i in idx[indeg[idx] != 1]:
        nodes[int(i)] = Node(int(i), "source" if indeg[i] == 0 else "confluence")

    segments: list[Segment] = []
    starts_at: dict[int, int] = {}
    for head in sorted(nodes, key=lambda k: flat_acc[k]):
        cells, i = [head], head
        while True:
            d = int(down[i])
            if d < 0 or not stream[d]:
                end = i                        # outlet at the last stream cell
                nodes.setdefault(end, Node(end, "outlet"))  # a one-cell stream stays "source"
                break
            if is_head(d):
                end = d                        # next confluence
                break
            cells.append(d)
            i = d
        seg = Segment(len(segments), cells, head, end)
        segments.append(seg)
        starts_at[head] = seg.key
    for seg in segments:
        nxt = starts_at.get(seg.to_node)
        if nxt is not None and nxt != seg.key:
            seg.downstream = nxt
            segments[nxt].upstream.append(seg.key)

    # Strahler / Shreve, upstream first (segments were created by ascending accumulation).
    for seg in sorted(segments, key=lambda s: flat_acc[s.from_node]):
        if not seg.upstream:
            seg.order, seg.shreve = 1, 1
        else:
            orders = [segments[u].order for u in seg.upstream]
            top = max(orders)
            seg.order = top + 1 if orders.count(top) >= 2 else top
            seg.shreve = sum(segments[u].shreve for u in seg.upstream)
        nodes[seg.from_node].order = max(nodes[seg.from_node].order, seg.order)
        if nodes[seg.to_node].node_type == "outlet":
            nodes[seg.to_node].order = max(nodes[seg.to_node].order, seg.order)
    return segments, nodes


class Geo:
    """Cell index → map / WGS84 coordinates for one flow model."""

    def __init__(self, model: FlowModel) -> None:
        self.m = model
        self.cols = model.shape[1]
        self.to4326 = Transformer.from_crs(model.crs, 4326, always_xy=True)

    def xy(self, i: int) -> tuple[float, float]:
        r, c = divmod(i, self.cols)
        return self.m.transform * (c + 0.5, r + 0.5)

    def line_xy(self, cells: list[int]) -> LineString:
        return LineString([self.xy(i) for i in cells])

    def to_wgs84(self, geom):
        return transform(lambda x, y, z=None: self.to4326.transform(x, y), geom)


def segment_attributes(seg: Segment, geo: Geo, km2: float) -> dict[str, Any]:
    m = geo.m
    path = seg.cells + ([seg.to_node] if seg.to_node != seg.cells[-1] else [])
    line = geo.line_xy(path) if len(path) > 1 else None
    length = line.length if line is not None else abs(m.transform.a)
    z0 = m.dem.flat[path[0]]
    z1 = m.dem.flat[path[-1]]
    slope = 100 * (z0 - z1) / length if np.isfinite(z0) and np.isfinite(z1) and length else None
    return {"path": path, "line": line, "length_m": round(length, 2),
            "upstream_area_km2": round(float(m.acc.flat[seg.cells[-1]]) / km2, 4),
            "channel_slope_pct": round(slope, 3) if slope is not None else None,
            "z_start": float(z0) if np.isfinite(z0) else None,
            "z_end": float(z1) if np.isfinite(z1) else None}


def total_length_at(model: FlowModel, down: np.ndarray, threshold_cells: float) -> float:
    """Stream length for a threshold, from D8 steps (cardinal = res, diagonal = res·√2)."""
    stream = (model.acc.ravel() >= threshold_cells) & model.valid.ravel()
    idx = np.flatnonzero(stream & (down >= 0))
    tgt = down[idx]
    ok = stream[tgt]
    idx, tgt = idx[ok], tgt[ok]
    cols = model.shape[1]
    diag = (idx // cols != tgt // cols) & (idx % cols != tgt % cols)
    res = abs(model.transform.a)
    return float(np.where(diag, res * math.sqrt(2), res).sum())


def flat_stream_fraction(model: FlowModel, down: np.ndarray, threshold_cells: float,
                         min_slope: float = 0.005) -> float:
    stream = (model.acc.ravel() >= threshold_cells) & model.valid.ravel()
    idx = np.flatnonzero(stream & (down >= 0))
    if idx.size == 0:
        return 0.0
    tgt = down[idx]
    dz = model.dem.flat[idx] - model.dem.flat[tgt]
    cols, res = model.shape[1], abs(model.transform.a)
    diag = (idx // cols != tgt // cols) & (idx % cols != tgt % cols)
    step = np.where(diag, res * math.sqrt(2), res)
    return float(np.mean(np.nan_to_num(dz / step, nan=0.0) < min_slope))


def compare(derived: list[LineString], reference: list[LineString], tolerance_m: float,
            extent) -> dict[str, Any]:
    """Buffer-based agreement in metres (inputs in a projected CRS).

    completeness = share of reference length within tolerance of a derived stream;
    correctness  = share of derived length within tolerance of a reference stream.
    """
    ref = [r.intersection(extent) for r in reference]
    ref = [r for r in ref if not r.is_empty and r.length > 0]
    if not ref:
        return {"available": False, "reason": "no reference streams inside the DEM extent"}
    d_union, r_union = unary_union(derived), unary_union(ref)
    d_buf, r_buf = d_union.buffer(tolerance_m), r_union.buffer(tolerance_m)
    d_len, r_len = d_union.length, r_union.length
    per_segment = [round(seg.intersection(r_buf).length / seg.length, 4) if seg.length else 0.0
                   for seg in derived]
    return {"available": True, "tolerance_m": tolerance_m,
            "derived_length_km": round(d_len / 1000, 3),
            "reference_length_km": round(r_len / 1000, 3),
            "completeness": round(r_union.intersection(d_buf).length / r_len, 4),
            "correctness": round(d_union.intersection(r_buf).length / d_len, 4) if d_len else 0,
            "per_segment_match": per_segment}


def corridors(lines: list[tuple[LineString, int]], width_per_order_m: float,
              min_order: int):
    parts = [line.buffer(width_per_order_m * order / 2, cap_style="flat")
             for line, order in lines if order >= min_order]
    return unary_union(parts) if parts else None


def as_feature(geom, props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "Feature", "geometry": mapping(geom), "properties": props}

