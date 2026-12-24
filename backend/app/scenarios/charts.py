"""Server-side SVG charts for M22 (same inks as the frontend chart components).

- storage: small multiples, one 2 px line per structure (no colour-only identity);
- availability: before (gray) vs after (blue) bars per scenario, with a legend and
  direct value labels on the bars only where they fit.
"""

from html import escape

SERIES, BEFORE = "#257de0", "#9a9a9a"
TEXT, MUTED, GRID, BASE = "#1f1f1f", "#666666", "#e7e7e7", "#c2c2c2"
STAMP = "CONCEPTUAL SCENARIO — not a flood forecast or safety assessment"


def _fmt(v: float) -> str:
    a = abs(v)
    return f"{v / 1e6:.2f} M" if a >= 1e6 else f"{v / 1e3:.1f} k" if a >= 1e3 else f"{v:.0f}"


def _frame(w: int, h: int, title: str, body: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
            f'font-family="sans-serif" role="img" aria-label="{escape(title)}">'
            f'<rect width="100%" height="100%" fill="#ffffff"/>'
            f'<text x="16" y="24" font-size="14" fill="{TEXT}">{escape(title)}</text>'
            f'<text x="16" y="{h - 8}" font-size="10" fill="{MUTED}">{STAMP}</text>{body}</svg>')


def storage_small_multiples(title: str, panels: list[tuple[str, list[float], float]]) -> str:
    """panels: (label, daily storage m³, gross storage m³)."""
    pw, ph, cols = 300, 140, 2
    rows = (len(panels) + cols - 1) // cols
    w, h = pw * cols + 32, ph * rows + 56
    body = ""
    for i, (label, ys, gross) in enumerate(panels):
        ox, oy = 16 + (i % cols) * pw, 40 + (i // cols) * ph
        iw, ih = pw - 60, ph - 46
        top = max(gross, max(ys, default=0.0), 1.0)
        n = max(len(ys) - 1, 1)
        pts = " ".join(f"{ox + 44 + iw * j / n:.1f},{oy + 20 + ih * (1 - y / top):.1f}"
                       for j, y in enumerate(ys))
        gy = oy + 20 + ih * (1 - gross / top)
        body += (f'<text x="{ox}" y="{oy + 10}" font-size="12" fill="{TEXT}">'
                 f'{escape(label)}</text>'
                 f'<line x1="{ox + 44}" y1="{oy + 20 + ih}" x2="{ox + 44 + iw}" '
                 f'y2="{oy + 20 + ih}" stroke="{BASE}"/>'
                 f'<line x1="{ox + 44}" y1="{gy:.1f}" x2="{ox + 44 + iw}" y2="{gy:.1f}" '
                 f'stroke="{GRID}" stroke-dasharray="4 3"/>'
                 f'<text x="{ox + 40}" y="{gy + 4:.1f}" font-size="10" fill="{MUTED}" '
                 f'text-anchor="end">{_fmt(gross)}</text>'
                 f'<text x="{ox + 44 + iw}" y="{gy - 4:.1f}" font-size="10" fill="{MUTED}" '
                 f'text-anchor="end">gross storage (m³)</text>'
                 f'<polyline points="{pts}" fill="none" stroke="{SERIES}" stroke-width="2" '
                 f'stroke-linejoin="round"/>'
                 f'<text x="{ox + 44}" y="{oy + 34 + ih}" font-size="10" fill="{MUTED}">day 1'
                 f'</text><text x="{ox + 44 + iw}" y="{oy + 34 + ih}" font-size="10" '
                 f'fill="{MUTED}" text-anchor="end">day {len(ys)}</text>')
    return _frame(w, h, title, body)


def availability_bars(title: str, groups: list[tuple[str, float, float]]) -> str:
    """groups: (scenario, before m³, after m³) of water leaving the network."""
    w, h = max(420, 110 * len(groups) + 120), 300
    ox, oy, ih = 70, 60, 180
    top = max([max(b, a) for _, b, a in groups] + [1.0])
    body = (f'<rect x="{w - 210}" y="34" width="10" height="10" fill="{BEFORE}" rx="2"/>'
            f'<text x="{w - 196}" y="43" font-size="11" fill="{TEXT}">before works</text>'
            f'<rect x="{w - 110}" y="34" width="10" height="10" fill="{SERIES}" rx="2"/>'
            f'<text x="{w - 96}" y="43" font-size="11" fill="{TEXT}">after works</text>'
            f'<line x1="{ox}" y1="{oy + ih}" x2="{w - 20}" y2="{oy + ih}" stroke="{BASE}"/>'
            f'<text x="{ox - 6}" y="{oy + 4}" font-size="10" fill="{MUTED}" '
            f'text-anchor="end">{_fmt(top)} m³</text>')
    step = (w - ox - 30) / max(len(groups), 1)
    for i, (name, b, a) in enumerate(groups):
        x = ox + 10 + i * step
        bw = min(34, step / 2 - 6)
        for j, (v, col) in enumerate(((b, BEFORE), (a, SERIES))):
            bh = ih * v / top
            bx = x + j * (bw + 2)
            body += (f'<rect x="{bx:.1f}" y="{oy + ih - bh:.1f}" width="{bw:.1f}" '
                     f'height="{max(bh, 0.5):.1f}" fill="{col}" rx="2"/>')
            if bh > 14:
                body += (f'<text x="{bx + bw / 2:.1f}" y="{oy + ih - bh - 4:.1f}" '
                         f'font-size="9" fill="{TEXT}" text-anchor="middle">{_fmt(v)}</text>')
        body += (f'<text x="{x + bw:.1f}" y="{oy + ih + 16}" font-size="10" fill="{TEXT}" '
                 f'text-anchor="middle">{escape(name)}</text>')
    return _frame(w, h, title, body)
