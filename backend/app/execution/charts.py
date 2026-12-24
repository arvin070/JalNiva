"""M28 Gantt chart (SVG). Critical tasks in blue, others in gray (identity also given in
the legend and by a 'critical' label), total float as a thin line after the bar,
milestones as diamonds, restricted months as a light band, today as a dashed line."""

from datetime import date, timedelta
from html import escape

from app.scenarios.charts import BASE, GRID, MUTED, SERIES, TEXT

OTHER, FLOAT, BAND = "#9a9a9a", "#5c5c5c", "#f1ede4"


def gantt(result: dict, readiness: dict | None, title: str, today: date | None = None) -> str:
    tasks = result.get("tasks", [])
    start = date.fromisoformat(result["start_date"])
    end = max([date.fromisoformat(t["late_finish"]) for t in tasks] + [start]) \
        + timedelta(days=1)
    span = max((end - start).days, 1)
    left, w, rh = 250, 960, 22
    iw = w - left - 30
    h = 92 + len(tasks) * rh + 40

    def x(d: date) -> float:
        return left + iw * (d - start).days / span

    body = ""
    restricted = set(result.get("calendar", {}).get("restricted_months") or [])
    d = date(start.year, start.month, 1)
    while d < end:
        nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        x0, x1 = x(max(d, start)), x(min(nxt, end))
        if d.month in restricted:
            body += (f'<rect x="{x0:.1f}" y="52" width="{x1 - x0:.1f}" '
                     f'height="{len(tasks) * rh + 8}" fill="{BAND}"/>')
        body += (f'<line x1="{x0:.1f}" y1="52" x2="{x0:.1f}" y2="{60 + len(tasks) * rh}" '
                 f'stroke="{GRID}"/><text x="{x0 + 3:.1f}" y="48" font-size="10" '
                 f'fill="{MUTED}">{d:%b %y}</text>')
        d = nxt
    status = (readiness or {}).get("tasks", {})
    for i, t in enumerate(tasks):
        y = 60 + i * rh
        es, ef = date.fromisoformat(t["early_start"]), date.fromisoformat(t["early_finish"])
        lf = date.fromisoformat(t["late_finish"])
        ink = SERIES if t["critical"] else OTHER
        st = status.get(t["id"], {}).get("status", "")
        tip = (f"{t['id']} {t['name']}: {es} → {ef}, float {t['total_float_days']} d"
               + (" · CRITICAL" if t["critical"] else "") + (f" · {st}" if st else "")
               + (f" · missing: {', '.join(t['missing'])}" if t["missing"] else ""))
        label = f"{t['id']} {t['name']}"[:38] + (" ⚠" if t["missing"] else "")
        body += (f'<g><title>{escape(tip)}</title><text x="{left - 8}" y="{y + 14}" '
                 f'font-size="11" fill="{TEXT}" text-anchor="end">{escape(label)}</text>')
        if t["kind"] == "milestone":
            cx = x(es)
            body += (f'<path d="M{cx:.1f},{y + 3} l7,8 l-7,8 l-7,-8 z" fill="{ink}" '
                     f'stroke="#ffffff" stroke-width="2"/>')
        else:
            x0, x1 = x(es), x(ef + timedelta(days=1))
            body += (f'<rect x="{x0:.1f}" y="{y + 4}" width="{max(x1 - x0, 2):.1f}" '
                     f'height="14" rx="4" fill="{ink}"/>')
            if t["total_float_days"] > 0:
                body += (f'<line x1="{x1:.1f}" y1="{y + 11}" x2="{x(lf + timedelta(days=1)):.1f}"'
                         f' y2="{y + 11}" stroke="{FLOAT}" stroke-width="1.5"/>')
        if st:
            body += (f'<text x="{w - 26}" y="{y + 14}" font-size="9" fill="{MUTED}" '
                     f'text-anchor="end">{escape(st.replace("_", " "))}</text>')
        body += "</g>"
    if today and start <= today <= end:
        body += (f'<line x1="{x(today):.1f}" y1="52" x2="{x(today):.1f}" '
                 f'y2="{60 + len(tasks) * rh}" stroke="{TEXT}" stroke-dasharray="4 3"/>')
    ly = 64 + len(tasks) * rh
    body += (f'<line x1="{left}" y1="{ly - 4}" x2="{left + iw}" y2="{ly - 4}" stroke="{BASE}"/>'
             f'<rect x="{left}" y="{ly + 6}" width="14" height="10" rx="3" fill="{SERIES}"/>'
             f'<text x="{left + 20}" y="{ly + 15}" font-size="10" fill="{TEXT}">critical</text>'
             f'<rect x="{left + 80}" y="{ly + 6}" width="14" height="10" rx="3" fill="{OTHER}"/>'
             f'<text x="{left + 100}" y="{ly + 15}" font-size="10" fill="{TEXT}">has float'
             f'</text><line x1="{left + 170}" y1="{ly + 11}" x2="{left + 190}" y2="{ly + 11}" '
             f'stroke="{FLOAT}" stroke-width="1.5"/><text x="{left + 196}" y="{ly + 15}" '
             f'font-size="10" fill="{TEXT}">total float</text>'
             f'<rect x="{left + 270}" y="{ly + 6}" width="14" height="10" fill="{BAND}"/>'
             f'<text x="{left + 290}" y="{ly + 15}" font-size="10" fill="{TEXT}">restricted '
             f'months</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
            f'font-family="sans-serif" role="img" aria-label="{escape(title)}">'
            f'<rect width="100%" height="100%" fill="#ffffff"/>'
            f'<text x="16" y="24" font-size="14" fill="{TEXT}">{escape(title)}</text>'
            f'<text x="16" y="{h - 8}" font-size="10" fill="{MUTED}">PRELIMINARY EXECUTION '
            f'PLAN — not an approved work programme</text>{body}</svg>')
