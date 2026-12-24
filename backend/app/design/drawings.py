"""Parameterised conceptual drawings (SVG) drawn to scale from engineer inputs only.

Every drawing carries a "CONCEPTUAL — NOT FOR CONSTRUCTION" stamp and shows only the
dimensions that were entered or derived geometrically.
"""

from html import escape

W, H, PAD = 720, 380, 60
STAMP = "CONCEPTUAL — NOT FOR CONSTRUCTION"
INK, MUTED, FILL, WATER = "#1f1f1f", "#666666", "#d9d4c7", "#a8c8e8"


def _svg(title: str, body: str, notes: list[str]) -> str:
    note_svg = "".join(f'<text x="{PAD}" y="{H - 34 + 14 * i}" font-size="11" '
                       f'fill="{MUTED}">{escape(n)}</text>' for i, n in enumerate(notes[:3]))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H + 20}" '
            f'font-family="sans-serif" role="img" aria-label="{escape(title)}">'
            f'<rect width="100%" height="100%" fill="#ffffff"/>'
            f'<text x="{PAD}" y="28" font-size="15" fill="{INK}">{escape(title)}</text>'
            f'<text x="{W - PAD}" y="28" font-size="12" fill="#b3261e" text-anchor="end" '
            f'font-weight="bold">{STAMP}</text>{body}{note_svg}</svg>')


def _scale(width_m: float, height_m: float) -> float:
    return min((W - 2 * PAD) / max(width_m, 1e-6), (H - 140) / max(height_m, 1e-6))


def _dim(x1, y1, x2, y2, label, offset=14):
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    return (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{MUTED}" '
            f'stroke-width="1" marker-start="url(#a)" marker-end="url(#a)"/>'
            f'<text x="{mx}" y="{my - offset / 2}" font-size="11" fill="{INK}" '
            f'text-anchor="middle">{escape(label)}</text>')


MARKER = ('<defs><marker id="a" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="6" '
          f'markerHeight="6" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
          f'fill="{MUTED}"/></marker></defs>')


def trapezoid_section(title: str, top: float, height: float, us: float, ds: float,
                      labels: dict[str, str], water_depth: float | None = None) -> str:
    base = top + (us + ds) * height
    s = _scale(base * 1.3, height * 1.4)
    ox = (W - base * s) / 2
    gy = H - 90  # ground / bed line
    pts = [(ox, gy), (ox + us * height * s, gy - height * s),
           (ox + (us * height + top) * s, gy - height * s), (ox + base * s, gy)]
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    body = MARKER + f'<line x1="{PAD / 2}" y1="{gy}" x2="{W - PAD / 2}" y2="{gy}" ' \
        f'stroke="{INK}" stroke-width="1.5"/>'
    if water_depth:
        wy = gy - min(water_depth, height) * s
        body += (f'<polygon points="{PAD / 2},{gy} {PAD / 2},{wy:.1f} '
                 f'{ox + us * (gy - wy) / s * s:.1f},{wy:.1f} {ox:.1f},{gy}" fill="{WATER}"/>')
    body += f'<polygon points="{poly}" fill="{FILL}" stroke="{INK}" stroke-width="2"/>'
    body += _dim(pts[1][0], pts[1][1] - 16, pts[2][0], pts[2][1] - 16, labels["top"])
    body += _dim(ox, gy + 22, ox + base * s, gy + 22, labels["base"])
    body += _dim(ox + base * s + 24, gy, ox + base * s + 24, gy - height * s, labels["height"])
    body += (f'<text x="{(pts[0][0] + pts[1][0]) / 2 - 8}" y="{gy - height * s / 2}" '
             f'font-size="11" fill="{INK}" text-anchor="end">{escape(labels["us"])}</text>'
             f'<text x="{(pts[2][0] + pts[3][0]) / 2 + 8}" y="{gy - height * s / 2}" '
             f'font-size="11" fill="{INK}">{escape(labels["ds"])}</text>')
    return _svg(title, body, labels.get("notes", []))


def pond_section(title: str, top_len: float, depth: float, z: float, bottom_len: float,
                 notes: list[str]) -> str:
    s = _scale(top_len * 1.2, depth * 2.2)
    ox = (W - top_len * s) / 2
    gy = 110
    pts = [(ox, gy), (ox + z * depth * s, gy + depth * s),
           (ox + (z * depth + bottom_len) * s, gy + depth * s), (ox + top_len * s, gy)]
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    body = MARKER + (f'<line x1="{PAD / 2}" y1="{gy}" x2="{W - PAD / 2}" y2="{gy}" '
                     f'stroke="{INK}" stroke-width="1.5"/>'
                     f'<polygon points="{poly}" fill="{WATER}" stroke="{INK}" stroke-width="2"/>')
    body += _dim(ox, gy - 16, ox + top_len * s, gy - 16, f"top length {top_len:g} m")
    body += _dim(pts[1][0], pts[1][1] + 20, pts[2][0], pts[2][1] + 20,
                 f"bottom length {bottom_len:g} m")
    body += _dim(ox + top_len * s + 24, gy, ox + top_len * s + 24, gy + depth * s,
                 f"depth {depth:g} m")
    body += (f'<text x="{pts[3][0] - 10}" y="{gy + depth * s / 2}" font-size="11" '
             f'fill="{INK}" text-anchor="end">side slope {z:g}H:1V</text>')
    return _svg(title, body, notes)


def render(name: str, inputs: dict, derived: dict) -> str | None:
    v = {k: i["value"] for k, i in inputs.items()}
    d = {k: o["value"] for k, o in derived.items() if o.get("status") == "computed"}
    notes = ["Drawn to scale from entered values. Foundation, cut-off, apron and spillway "
             "details are not shown and must be designed."]
    try:
        if name == "check_dam":
            return trapezoid_section(
                "Check dam — conceptual cross-section at axis", v["crest_width_m"],
                v["weir_height_m"], v["upstream_slope_h_per_v"], v["downstream_slope_h_per_v"],
                {"top": f"crest width {v['crest_width_m']:g} m",
                 "base": f"base width {d['base_width_m']:g} m",
                 "height": f"weir height {v['weir_height_m']:g} m",
                 "us": f"u/s {v['upstream_slope_h_per_v']:g}H:1V",
                 "ds": f"d/s {v['downstream_slope_h_per_v']:g}H:1V",
                 "notes": [*notes, f"Crest length {v['crest_length_m']:g} m; material: "
                                   f"{v.get('material_option', 'not given')}."]},
                water_depth=v["weir_height_m"])
        if name == "percolation_tank":
            return trapezoid_section(
                "Percolation tank embankment — conceptual cross-section", v["top_width_m"],
                v["embankment_height_m"], v["upstream_slope_h_per_v"],
                v["downstream_slope_h_per_v"],
                {"top": f"top width {v['top_width_m']:g} m",
                 "base": f"base width {d['base_width_m']:g} m",
                 "height": f"height {v['embankment_height_m']:g} m",
                 "us": f"u/s {v['upstream_slope_h_per_v']:g}H:1V",
                 "ds": f"d/s {v['downstream_slope_h_per_v']:g}H:1V",
                 "notes": [*notes, f"Embankment length {v['embankment_length_m']:g} m."]})
        if name == "farm_pond":
            return pond_section("Farm pond — conceptual cross-section (long axis)",
                                v["top_length_m"], v["depth_m"], v["side_slope_h_per_v"],
                                d["bottom_length_m"], notes)
    except KeyError:
        return None  # not enough inputs to draw
    return None
