"""M28 scheduling: work breakdown from a BOQ, calendar-aware critical-path method.

Each task has an amount of work and a daily capacity that depends on the calendar:
- work tasks:     work = BOQ quantity; capacity = output/day (× machines for machine work)
                  × labour availability of the month (crew tasks), 0 on non-working days,
                  holidays, and — for season-sensitive tasks — restricted months;
- fixed tasks:    work = duration in days; capacity 1 on working days ("working") or every
                  day ("calendar", e.g. curing, procurement lead time);
- milestones:     zero work.
Forward pass: a task starts on the first day with capacity after its predecessors finish
(and not before its budget stage is released) and progresses day by day until its work is
done. Backward pass: the same consumption from the latest finish. Total float = late start
− early start (calendar days); zero float is critical.
Nothing is assumed: a missing quantity, output or duration makes the task 'incomplete'
(it is scheduled with zero work and flagged), and the plan is marked incomplete.
"""

from datetime import date, timedelta
from typing import Any

HORIZON = 3650


def evaluate_parameters(params: dict) -> dict[str, Any]:
    return {k: v["value"] for k, v in params.items()}


class Calendar:
    def __init__(self, start: date, p: dict[str, Any]):
        self.start = start
        self.weekdays = set(p.get("working_weekdays") or [])
        self.holidays = {date.fromisoformat(d) for d in p.get("holidays") or []}
        self.restricted = set(p.get("restricted_months") or [])
        self.labour = {int(k): float(v) for k, v in
                       (p.get("labour_availability_by_month") or {}).items()}

    def day(self, i: int) -> date:
        return self.start + timedelta(days=i)

    def working(self, i: int) -> bool:
        d = self.day(i)
        return d.weekday() in self.weekdays and d not in self.holidays

    def capacity(self, t: dict, i: int) -> float:
        d = self.day(i)
        if t["kind"] == "milestone":
            return 0.0
        if t.get("calendar") == "calendar":
            return 1.0
        if not self.working(i):
            return 0.0
        if t.get("season") and d.month in self.restricted:
            return 0.0
        if t["kind"] == "fixed":
            return 1.0
        cap = t["rate"]
        if t.get("crew"):
            cap *= self.labour.get(d.month, 1.0)
        return cap


def _forward(cal: Calendar, t: dict, es: int) -> tuple[int, int]:
    if t["work"] <= 0:
        return es, es
    left, i, first = t["work"], es, None
    while left > 1e-9:
        if i - es > HORIZON:
            raise ValueError(f"{t['id']}: cannot finish within {HORIZON} days with the given "
                             "calendar and availability")
        c = cal.capacity(t, i)
        if c > 0:
            first = i if first is None else first
            left -= c
        i += 1
    return first, i


def _backward(cal: Calendar, t: dict, lf: int, floor: int) -> int:
    if t["work"] <= 0:
        return lf
    left, i = t["work"], lf - 1
    while left > 1e-9:
        if lf - i > HORIZON or i < floor - HORIZON:
            raise ValueError(f"{t['id']}: backward pass did not converge")
        c = cal.capacity(t, i)
        if c > 0:
            left -= c
        i -= 1
    return i + 1


def topo(tasks: list[dict]) -> list[dict]:
    by = {t["id"]: t for t in tasks}
    out, mark = [], {}

    def visit(k):
        if mark.get(k) == 1:
            raise ValueError(f"dependency cycle at {k}")
        if mark.get(k) == 2:
            return
        mark[k] = 1
        for d in by[k]["depends"]:
            visit(d)
        mark[k] = 2
        out.append(by[k])

    for t in tasks:
        visit(t["id"])
    return out


def schedule(tasks: list[dict], start: date, p: dict[str, Any],
             stage_day: dict[int, int]) -> dict[str, Any]:
    """tasks: id, name, kind, work, rate, depends, calendar, season, crew, stage."""
    cal = Calendar(start, p)
    order = topo(tasks)
    res: dict[str, dict] = {}
    for t in order:
        es = max([res[d]["ef"] for d in t["depends"]] + [stage_day.get(t["stage"], 0), 0])
        s, f = _forward(cal, t, es)
        res[t["id"]] = {"es": s, "ef": f}
    finish = max(r["ef"] for r in res.values())
    succ: dict[str, list[str]] = {t["id"]: [] for t in tasks}
    for t in tasks:
        for d in t["depends"]:
            succ[d].append(t["id"])
    for t in reversed(order):
        lf = min([res[s]["ls"] for s in succ[t["id"]]] + [finish])
        ls = _backward(cal, t, lf, res[t["id"]]["es"])
        res[t["id"]].update(lf=lf, ls=ls, float_days=ls - res[t["id"]]["es"])
    crit = [t["id"] for t in order if res[t["id"]]["float_days"] <= 0]
    return {"tasks": res, "finish_day": finish, "critical": crit, "calendar": cal}


def histogram(tasks: list[dict], sched: dict, cal: Calendar) -> dict[str, Any]:
    """Daily crew and machines on active work days, by month: peak and person-days."""
    months: dict[str, dict] = {}
    for t in tasks:
        r = sched["tasks"][t["id"]]
        for i in range(r["es"], r["ef"]):
            if cal.capacity(t, i) <= 0 or t["kind"] == "procurement":
                continue
            m = cal.day(i).strftime("%Y-%m")
            row = months.setdefault(m, {"days": {}, "person_days": 0.0, "machine_days": 0.0})
            dd = row["days"].setdefault(i, {"crew": 0.0, "machines": 0.0})
            dd["crew"] += t.get("crew") or 0
            dd["machines"] += t.get("machines") or 0
            row["person_days"] += t.get("crew") or 0
            row["machine_days"] += t.get("machines") or 0
    out = {}
    for m, row in sorted(months.items()):
        out[m] = {"peak_crew": max((d["crew"] for d in row["days"].values()), default=0),
                  "peak_machines": max((d["machines"] for d in row["days"].values()),
                                       default=0),
                  "person_days": round(row["person_days"], 1),
                  "machine_days": round(row["machine_days"], 1),
                  "over_pool_days": sorted(cal.day(i).isoformat() for i, d in
                                           row["days"].items()
                                           if p_pool(cal) and d["crew"] > p_pool(cal))}
    return out


def p_pool(cal: Calendar) -> float | None:
    return getattr(cal, "pool", None)


def cash_flow(tasks: list[dict], sched: dict, cal: Calendar, cost: dict[str, float],
              releases: list[dict]) -> dict[str, Any]:
    """Spread each task's cost over its active days; compare with cumulative releases."""
    month: dict[str, float] = {}
    for t in tasks:
        amt = sum(cost.get(c, 0.0) for c in t.get("cost_codes", []))
        r = sched["tasks"][t["id"]]
        days = [i for i in range(r["es"], r["ef"]) if cal.capacity(t, i) > 0] or [r["es"]]
        if not amt:
            continue
        for i in days:
            m = cal.day(i).strftime("%Y-%m")
            month[m] = month.get(m, 0.0) + amt / len(days)
    rel_by_month: dict[str, float] = {}
    for s in releases:
        if s.get("date"):
            m = s["date"][:7]
            rel_by_month[m] = rel_by_month.get(m, 0.0) + float(s.get("amount") or 0)
    rows, spent, released, short = [], 0.0, 0.0, []
    for m in sorted(set(month) | set(rel_by_month)):
        spent += month.get(m, 0.0)
        released += rel_by_month.get(m, 0.0)
        rows.append({"month": m, "spend": round(month.get(m, 0.0), 2),
                     "cumulative_spend": round(spent, 2),
                     "cumulative_released": round(released, 2)})
        if spent > released + 0.01:
            short.append(m)
    return {"months": rows, "shortfall_months": short}


def task_rows(template: list[dict], boq: dict[str, float | None], p: dict[str, Any]
              ) -> tuple[list[dict], list[dict]]:
    """Template tasks → schedulable tasks with work, rate and missing inputs."""
    tasks, skipped = [], []
    present = {t["id"] for t in template
               if not t.get("when_boq") or boq.get(t["when_boq"]) is not None}
    for t in template:
        if t["id"] not in present:
            skipped.append({"id": t["id"], "reason": f"BOQ item {t['when_boq']} not present"})
            continue
        missing = []
        row = {"id": t["id"], "name": t["name"], "kind": t["kind"],
               "depends": [d for d in t.get("depends", []) if d in present],
               "calendar": t.get("calendar", "working"), "season": t.get("season", False),
               "stage": t.get("stage", 1), "construction": t.get("construction", False),
               "inspection": t.get("inspection", False), "cost_codes": t.get("cost_codes", []),
               "materials": t.get("materials", []), "crew": None, "machines": None,
               "work": 0.0, "rate": 0.0}
        if t.get("crew_param"):
            row["crew"] = p.get(t["crew_param"])
            if row["crew"] is None:
                missing.append(t["crew_param"])
        if t["kind"] in ("fixed", "procurement"):
            dur = p.get(t["duration_param"])
            if dur is None:
                missing.append(t["duration_param"])
            row["work"] = float(dur or 0)
            row["unit"] = "days"
        elif t["kind"] == "work":
            q = boq.get(t["boq"])
            out = p.get(t["output_param"])
            if q is None:
                missing.append(f"BOQ {t['boq']} quantity")
            if out is None:
                missing.append(t["output_param"])
            if t.get("per_machine"):
                row["machines"] = p.get("machines_available")
                if row["machines"] is None:
                    missing.append("machines_available")
            row["work"] = float(q or 0)
            mult = (row["machines"] or 0) if t.get("per_machine") else 1
            row["rate"] = float(out or 0) * mult
            row["boq"], row["quantity"], row["output_per_day"] = t["boq"], q, out
        row["missing"] = missing
        if missing:
            row["work"] = 0.0
        tasks.append(row)
    return tasks, skipped
