"""Server-side SVG charts for M26 (same inks as the M22 charts).

- breakdown: one horizontal bar per cost category (expected), a gray low–high range line
  through it, the expected value labelled at the bar end — one hue, magnitude only;
- lifecycle: cumulative present value by year, expected as a 2 px line with the low–high
  band as a light fill, end values labelled.
The stamp line carries the estimate's label (DEMONSTRATION / UNVERIFIED / INDICATIVE).
"""

from html import escape

from app.scenarios.charts import BASE, GRID, MUTED, SERIES, TEXT, _fmt

RANGE, BAND = "#5c5c5c", "#d6e6fa"
LABELS = {"materials": "Materials", "labour": "Labour", "machinery": "Machinery",
          "transport": "Transport", "civil_works": "Civil works (composite)",
          "mitigation": "Mitigation & restoration", "other": "Other",
          "contingency": "Contingency", "land": "Land"}


def _frame(w: int, h: int, title: str, stamp: str, body: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
            f'font-family="sans-serif" role="img" aria-label="{escape(title)}">'
            f'<rect width="100%" height="100%" fill="#ffffff"/>'
            f'<text x="16" y="24" font-size="14" fill="{TEXT}">{escape(title)}</text>'
            f'<text x="16" y="{h - 8}" font-size="10" fill="{MUTED}">{escape(stamp)}</text>'
            f'{body}</svg>')


def breakdown(result: dict, title: str) -> str:
    cur = result.get("currency") or ""
    rows = [(LABELS.get(c, c), v) for c, v in result.get("by_category", {}).items()
            if c != "land"]
    if any(result.get("contingency", {}).values()):
        rows.append((LABELS["contingency"], result["contingency"]))
    if any(result.get("land", {}).values()):
        rows.append((LABELS["land"], result["land"]))
    bh, gap, left, w = 18, 12, 180, 720
    h = 70 + len(rows) * (bh + gap) + 30
    top = max([v["high"] for _, v in rows] + [1.0])
    iw = w - left - 90
    body = ""
    for k in range(5):
        x = left + iw * k / 4
        body += (f'<line x1="{x:.1f}" y1="40" x2="{x:.1f}" y2="{h - 40}" stroke="{GRID}"/>'
                 f'<text x="{x:.1f}" y="{h - 26}" font-size="10" fill="{MUTED}" '
                 f'text-anchor="middle">{_fmt(top * k / 4)}</text>')
    for i, (label, v) in enumerate(rows):
        y = 48 + i * (bh + gap)
        bw = max(iw * v["expected"] / top, 1)
        lo, hi = left + iw * v["low"] / top, left + iw * v["high"] / top
        tip = (f"{label}: expected {v['expected']:,.0f} {cur} "
               f"(low {v['low']:,.0f}, high {v['high']:,.0f})")
        body += (f'<g><title>{escape(tip)}</title>'
                 f'<text x="{left - 8}" y="{y + 13}" font-size="11" fill="{TEXT}" '
                 f'text-anchor="end">{escape(label)}</text>'
                 f'<rect x="{left}" y="{y}" width="{bw:.1f}" height="{bh}" rx="4" '
                 f'fill="{SERIES}"/>'
                 f'<line x1="{lo:.1f}" y1="{y + bh / 2}" x2="{hi:.1f}" y2="{y + bh / 2}" '
                 f'stroke="{RANGE}" stroke-width="2"/>'
                 f'<text x="{max(hi, left + bw) + 6:.1f}" y="{y + 13}" font-size="11" '
                 f'fill="{TEXT}">{_fmt(v["expected"])}</text></g>')
    body += (f'<line x1="{left}" y1="40" x2="{left}" y2="{h - 40}" stroke="{BASE}"/>'
             f'<text x="{w - 16}" y="24" font-size="10" fill="{MUTED}" text-anchor="end">'
             f'bar = expected · line = low–high · {escape(cur)}</text>')
    return _frame(w, h, title, result.get("label", ""), body)


def lifecycle(result: dict, title: str) -> str:
    lc = result.get("lifecycle") or {}
    w, h, left, top_m = 720, 320, 70, 44
    if lc.get("status") != "computed":
        return _frame(w, 90, title, result.get("label", ""),
                      f'<text x="16" y="52" font-size="12" fill="{TEXT}">Lifecycle not '
                      f'computed: missing {escape(", ".join(lc.get("missing", [])))}</text>')
    s = lc["series"]
    n = len(s["expected"]) - 1
    iw, ih = w - left - 80, h - top_m - 60
    top = max(max(s["high"]), 1.0)

    def pt(t, v):
        return f"{left + iw * t / max(n, 1):.1f},{top_m + ih * (1 - v / top):.1f}"

    band = " ".join(pt(t, v) for t, v in enumerate(s["high"])) + " " + " ".join(
        pt(t, v) for t, v in reversed(list(enumerate(s["low"]))))
    line = " ".join(pt(t, v) for t, v in enumerate(s["expected"]))
    body = ""
    for k in range(5):
        y = top_m + ih * (1 - k / 4)
        body += (f'<line x1="{left}" y1="{y:.1f}" x2="{left + iw}" y2="{y:.1f}" '
                 f'stroke="{GRID}"/><text x="{left - 6}" y="{y + 3:.1f}" font-size="10" '
                 f'fill="{MUTED}" text-anchor="end">{_fmt(top * k / 4)}</text>')
    for t in range(0, n + 1, max(1, n // 6)):
        body += (f'<text x="{left + iw * t / max(n, 1):.1f}" y="{top_m + ih + 14}" '
                 f'font-size="10" fill="{MUTED}" text-anchor="middle">{t}</text>')
    e = s["expected"][-1]
    body += (f'<polygon points="{band}" fill="{BAND}"/>'
             f'<polyline points="{line}" fill="none" stroke="{SERIES}" stroke-width="2"/>'
             f'<line x1="{left}" y1="{top_m + ih}" x2="{left + iw}" y2="{top_m + ih}" '
             f'stroke="{BASE}"/>'
             f'<text x="{left + iw / 2}" y="{top_m + ih + 30}" font-size="10" fill="{MUTED}" '
             f'text-anchor="middle">year (present value, {lc["discount_rate_pct"]:g}% '
             f'real discount)</text>'
             f'<text x="{left + iw + 6}" y="{top_m + ih * (1 - e / top) + 4:.1f}" '
             f'font-size="11" fill="{TEXT}">{_fmt(e)}</text>'
             f'<text x="{w - 16}" y="24" font-size="10" fill="{MUTED}" text-anchor="end">'
             f'line = expected · band = low–high</text>')
    for t, v in enumerate(s["expected"]):
        body += (f'<circle cx="{pt(t, v).split(",")[0]}" cy="{pt(t, v).split(",")[1]}" '
                 f'r="6" fill="transparent"><title>year {t}: {v:,.0f} (low '
                 f'{s["low"][t]:,.0f}, high {s["high"][t]:,.0f})</title></circle>')
    return _frame(w, h, title, result.get("label", ""), body)
