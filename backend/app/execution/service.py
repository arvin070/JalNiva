"""M28 service: build an execution plan from a reviewed design's BOQ, report readiness from
recorded permissions and approvals, and generate the maintenance calendar."""

import calendar as pycal
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.execution import engine as xe
from app.models.boq import BoqDocument, BoqItem
from app.models.costing import CostEstimate
from app.models.design import DesignRecord
from app.models.execution import ExecutionPlan, ExecutionRecord
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.services import rulesets

PERMIT_OK = ("verified_obtained", "verified_not_required")
GATES = {"technical_sanction": "technical sanction", "administrative_approval":
         "administrative approval"}


def validate_template(content: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in ("kind", "version", "parameters", "templates", "notice")
            if k not in content]
    for st, t in content.get("templates", {}).items():
        ids = {x["id"] for x in t.get("tasks", [])}
        for x in t.get("tasks", []):
            if x.get("kind") not in ("work", "fixed", "procurement", "milestone"):
                errs.append(f"{st}.{x.get('id')}: bad kind")
            for d in x.get("depends", []):
                if d not in ids:
                    errs.append(f"{st}.{x['id']}: unknown dependency {d}")
            for k in ("output_param", "duration_param", "crew_param"):
                if x.get(k) and x[k] not in content.get("parameters", {}):
                    errs.append(f"{st}.{x['id']}: unknown parameter {x[k]}")
        try:
            xe.topo([{"id": x["id"], "depends": x.get("depends", [])}
                     for x in t.get("tasks", [])])
        except (ValueError, KeyError) as e:
            errs.append(f"{st}: {e}")
    return errs


def template(db: Session, version: str | None, structure: str) -> tuple[dict, dict, dict]:
    content, meta = rulesets.resolve(db, "execution_template", version)
    t = content["templates"].get(structure)
    if t is None:
        raise ValidationAppError(f"No execution template for {structure}")
    return t, content, meta


def check_parameters(content: dict, params: dict) -> dict:
    out = {}
    for k, p in (params or {}).items():
        if k not in content["parameters"]:
            raise ValidationAppError(f"Unknown execution parameter '{k}'",
                                     details={"known": sorted(content["parameters"])})
        if not isinstance(p, dict) or p.get("value") is None or not p.get("source"):
            raise ValidationAppError(f"Parameter '{k}' needs value and source")
        out[k] = {"value": p["value"], "source": str(p["source"])}
    v = {k: x["value"] for k, x in out.items()}
    if "working_weekdays" in v and (not isinstance(v["working_weekdays"], list) or any(
            d not in range(7) for d in v["working_weekdays"])):
        raise ValidationAppError("working_weekdays: a list of 0–6 (Monday = 0)")
    if "restricted_months" in v and any(m not in range(1, 13)
                                        for m in v["restricted_months"]):
        raise ValidationAppError("restricted_months: a list of 1–12")
    for m, f in (v.get("labour_availability_by_month") or {}).items():
        if int(m) not in range(1, 13) or not 0 <= float(f) <= 1:
            raise ValidationAppError("labour_availability_by_month: month 1–12 → 0–1")
    for d in v.get("holidays") or []:
        date.fromisoformat(d)
    return out


def check_stages(stages: list[dict]) -> list[dict]:
    out = []
    for s in stages or []:
        if not s.get("source") or s.get("stage") is None:
            raise ValidationAppError("Each budget stage needs stage, source and (when known) "
                                     "planned_release_date and amount")
        if s.get("planned_release_date"):
            date.fromisoformat(s["planned_release_date"])
        out.append({"stage": int(s["stage"]), "amount": s.get("amount"),
                    "planned_release_date": s.get("planned_release_date"),
                    "source": s["source"]})
    return out


def _cost_by_code(est: CostEstimate | None) -> tuple[dict[str, float], str | None]:
    if est is None:
        return {}, None
    r = est.result
    out = {ln["code"]: ln["amount"]["expected"] for ln in r.get("lines", [])
           if ln.get("status") == "priced"}
    return out, r.get("label")


def build(db: Session, plan: ExecutionPlan) -> dict[str, Any]:
    rec = db.get(DesignRecord, plan.design_record_id)
    boq = db.get(BoqDocument, plan.boq_document_id)
    tpl, content, meta = template(db, plan.template_version, rec.structure_type)
    p = xe.evaluate_parameters(plan.parameters)
    items = {i.code: i for i in db.scalars(select(BoqItem).where(
        BoqItem.document_id == boq.id))}
    qty = {c: i.quantity for c, i in items.items()}
    tasks, skipped = xe.task_rows(tpl["tasks"], qty, p)
    warnings, missing_p = [], set()
    if "working_weekdays" not in p:
        missing_p.add("working_weekdays")
        warnings.append("working_weekdays not given: no working days, so no work can be "
                        "scheduled")
    if "restricted_months" not in p:
        warnings.append("restricted_months not given: no seasonal restriction applied")
    stage_day, stage_rows = {}, []
    for s in plan.budget_stages:
        d = s.get("planned_release_date")
        if d:
            stage_day[s["stage"]] = max(0, (date.fromisoformat(d) - plan.start_date).days)
        stage_rows.append({**s, "release_day": stage_day.get(s["stage"])})
    used_stages = sorted({t["stage"] for t in tasks})
    for st in used_stages:
        if st not in stage_day:
            warnings.append(f"budget stage {st} has no planned release date: its tasks are "
                            "scheduled from the start date")
    try:
        sch = xe.schedule(tasks, plan.start_date, p, stage_day)
    except ValueError as e:
        raise ValidationAppError(f"Cannot schedule: {e}") from e
    cal = sch["calendar"]
    cal.pool = p.get("labour_pool_persons")
    day = cal.day
    rows = []
    for t in tasks:
        r = sch["tasks"][t["id"]]
        missing_p.update(m for m in t["missing"] if not m.startswith("BOQ"))
        season_hit = sorted({day(i).strftime("%Y-%m") for i in range(r["es"], r["ef"])
                             if t["season"] and day(i).month in cal.restricted})
        rows.append({"id": t["id"], "name": t["name"], "kind": t["kind"],
                     "construction": t["construction"], "inspection": t["inspection"],
                     "stage": t["stage"], "depends": t["depends"],
                     "boq": t.get("boq"), "quantity": t.get("quantity"),
                     "output_per_day": t.get("output_per_day"),
                     "crew_persons": t["crew"], "machines": t["machines"],
                     "early_start": day(r["es"]).isoformat(),
                     "early_finish": day(max(r["ef"] - 1, r["es"])).isoformat(),
                     "late_start": day(r["ls"]).isoformat(),
                     "late_finish": day(max(r["lf"] - 1, r["ls"])).isoformat(),
                     "span_days": r["ef"] - r["es"], "total_float_days": r["float_days"],
                     "critical": t["id"] in sch["critical"],
                     "paused_by_season": season_hit, "missing": t["missing"],
                     "cost_codes": t["cost_codes"]})
    by = {r["id"]: r for r in rows}
    procurement = []
    for t in tasks:
        if t["kind"] != "procurement":
            continue
        succ = [r for r in rows if t["id"] in r["depends"]]
        need_by = min((r["early_start"] for r in succ), default=None)
        procurement.append({
            "task": t["id"], "name": t["name"],
            "materials": [{"boq": c, "description": items[c].description, "unit": items[c].unit,
                           "quantity": items[c].quantity} for c in t["materials"]
                          if c in items],
            "lead_time_days": t["work"], "place_order_by": by[t["id"]]["late_start"],
            "earliest_order": by[t["id"]]["early_start"], "needed_by": need_by,
            "missing": t["missing"]})
    cost, cost_label = _cost_by_code(db.get(CostEstimate, plan.cost_estimate_id)
                                     if plan.cost_estimate_id else None)
    rel = [{"date": s["planned_release_date"], "amount": s.get("amount")}
           for s in plan.budget_stages]
    cash = xe.cash_flow(tasks, sch, cal, cost, rel) if cost else None
    hist = xe.histogram(tasks, sch, cal)
    over = [m for m, v in hist.items() if v["over_pool_days"]]
    if over:
        warnings.append(f"crew needed exceeds labour_pool_persons in {', '.join(over)}: "
                        "re-sequence or add labour (no automatic levelling)")
    if cash and cash["shortfall_months"]:
        warnings.append("planned spending exceeds cumulative releases in "
                        + ", ".join(cash["shortfall_months"]))
    incomplete = [r["id"] for r in rows if r["missing"]]
    lab = items.get("LB-1")
    mc = items.get("MC-1")
    return {"notice": content["notice"], "template": meta,
            "structure_type": rec.structure_type,
            "design_revision": rec.current_revision, "boq_revision": boq.revision,
            "start_date": plan.start_date.isoformat(),
            "finish_date": day(max(sch["finish_day"] - 1, 0)).isoformat(),
            "duration_days": sch["finish_day"], "complete": not incomplete and not missing_p,
            "incomplete_tasks": incomplete, "missing_parameters": sorted(missing_p),
            "skipped_tasks": skipped, "tasks": rows, "critical_path": sch["critical"],
            "procurement": procurement, "budget_stages": stage_rows,
            "resources": {"by_month": hist,
                          "boq_labour_person_days": lab.quantity if lab else None,
                          "boq_machine_hours": mc.quantity if mc else None,
                          "labour_pool_persons": p.get("labour_pool_persons"),
                          "machines_available": p.get("machines_available")},
            "cash_flow": cash, "cost_label": cost_label,
            "calendar": {"working_weekdays": p.get("working_weekdays"),
                         "restricted_months": sorted(cal.restricted),
                         "holidays": p.get("holidays") or [],
                         "labour_availability_by_month": p.get(
                             "labour_availability_by_month")},
            "warnings": warnings,
            "method": "Calendar-aware critical path: daily capacity from outputs, crew "
                      "availability by month, working days, holidays and restricted months; "
                      "forward and backward passes; total float in calendar days."}


def stale(db: Session, plan: ExecutionPlan) -> list[str]:
    out = []
    boq = db.get(BoqDocument, plan.boq_document_id)
    rec = db.get(DesignRecord, plan.design_record_id)
    if boq.revision != plan.boq_revision:
        out.append(f"BOQ changed (revision {plan.boq_revision} → {boq.revision})")
    if rec.status != "concept_reviewed" or rec.current_revision != boq.design_revision:
        out.append("the design changed since the BOQ")
    return out


# ---------------------------------------------------------------- readiness ------------

def records(db: Session, plan: ExecutionPlan, valid_only: bool = True) -> list[ExecutionRecord]:
    q = select(ExecutionRecord).where(ExecutionRecord.plan_id == plan.id)
    if valid_only:
        q = q.where(ExecutionRecord.status == "valid")
    return list(db.scalars(q.order_by(ExecutionRecord.record_date,
                                      ExecutionRecord.created_at)))


def permission_status(db: Session, plan: ExecutionPlan) -> dict[str, Any]:
    from app.api.v1.endpoints.compliance import build as compliance_build
    rec = db.get(DesignRecord, plan.design_record_id)
    c = db.get(CandidateSite, rec.candidate_site_id) if rec.candidate_site_id else None
    if c is None:
        return {"blockers": ["design has no candidate site: permissions cannot be checked"],
                "items": []}
    prev = db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id == plan.project_id,
        AnalysisResult.kind == "permission_checklist").order_by(
        AnalysisResult.created_at.desc()).limit(1))
    facts = (prev.params.get("project_facts") if prev else None) or {}
    out, meta = compliance_build(db, plan.project_id, [c], None, facts)
    item = out[str(c.id)]
    blockers = [f"permission '{i['title']}' not verified "
                f"({i['verification'].get('status')})"
                + (" — applicability undetermined" if i["applicability"] == "undetermined"
                   else "") for i in item["items"]
                if i["verification"].get("status") not in PERMIT_OK]
    if not prev:
        blockers.append("no permission checklist has been prepared (M18)")
    return {"blockers": blockers, "registry": meta,
            "items": [{"rule_id": i["rule_id"], "title": i["title"],
                       "status": i["verification"].get("status")} for i in item["items"]]}


def readiness(db: Session, plan: ExecutionPlan) -> dict[str, Any]:
    recs = records(db, plan)
    have = {r.record_type for r in recs}
    released = {r.stage for r in recs if r.record_type == "budget_release"}
    prog: dict[str, set] = {}
    insp: dict[str, str] = {}
    for r in recs:
        if r.record_type == "progress":
            prog.setdefault(r.task_id, set()).add(r.outcome)
        if r.record_type == "inspection":
            insp[r.task_id] = r.outcome
    perm = permission_status(db, plan)
    tasks = plan.result.get("tasks", [])

    def done(tid):
        t = next((x for x in tasks if x["id"] == tid), None)
        if t and t["kind"] == "milestone":
            return insp.get(tid) == "passed"
        return "completed" in prog.get(tid, set())

    out = {}
    for t in tasks:
        b = []
        if t["construction"] or t["kind"] == "procurement":
            for k, label in GATES.items():
                if k not in have:
                    b.append(f"no {label} recorded")
            if t["stage"] not in released:
                b.append(f"budget stage {t['stage']} release not recorded")
        if t["construction"]:
            b += perm["blockers"]
        pend = [d for d in t["depends"] if not done(d)]
        if pend:
            b.append("waiting for " + ", ".join(pend))
        if t["missing"]:
            b.append("plan incomplete for this task: " + ", ".join(t["missing"]))
        if t["kind"] == "milestone":
            state = ("passed" if insp.get(t["id"]) == "passed" else
                     "failed" if insp.get(t["id"]) == "failed" else
                     "ready_for_inspection" if not pend else "blocked")
        elif "completed" in prog.get(t["id"], set()):
            state = "completed"
        elif "started" in prog.get(t["id"], set()):
            state = "in_progress"
        else:
            state = "ready_to_start" if not b else "blocked"
        out[t["id"]] = {"status": state, "blockers": [] if state in ("completed",
                                                                     "in_progress",
                                                                     "passed") else b}
    return {"tasks": out, "permissions": perm,
            "approvals": {k: k in have for k in GATES},
            "released_stages": sorted(s for s in released if s is not None)}


# ---------------------------------------------------------------- maintenance ----------

def _season_edges(restricted: list[int]) -> tuple[int | None, int | None]:
    rs = set(restricted)
    if not rs or len(rs) == 12:
        return None, None
    first = next(m for m in range(1, 13) if m in rs and ((m - 2) % 12 + 1) not in rs)
    last = next(m for m in range(1, 13) if m in rs and (m % 12 + 1) not in rs)
    return (first - 2) % 12 + 1, last % 12 + 1


def maintenance(db: Session, plan: ExecutionPlan, years: int | None = None) -> dict[str, Any]:
    rec = db.get(DesignRecord, plan.design_record_id)
    tpl, _, _ = template(db, plan.template_version, rec.structure_type)
    p = xe.evaluate_parameters(plan.parameters)
    comp = next((r for r in records(db, plan) if r.record_type == "inspection"
                 and r.task_id == "IN2" and r.outcome == "passed"), None)
    start = comp.record_date if comp else date.fromisoformat(plan.result["finish_date"])
    basis = "completion inspection record" if comp else "planned finish date"
    life = None
    if plan.cost_estimate_id:
        est = db.get(CostEstimate, plan.cost_estimate_id)
        lc = (est.result.get("lifecycle") or {}) if est else {}
        life = lc.get("design_life_years")
    years = years or life or 10
    before, after = _season_edges(p.get("restricted_months") or [])
    events, unscheduled = [], []
    for m in tpl["maintenance"]:
        every = m.get("every_years") or p.get(m.get("every_years_param") or "")
        month = before if m["timing"] == "before_restricted" else after
        if not every or month is None:
            unscheduled.append({"id": m["id"], "activity": m["activity"], "reason":
                                "no interval: give " + m.get("every_years_param", "")
                                if not every else "restricted_months not given"})
            continue
        for y in range(1, years + 1):
            if y % int(every):
                continue
            yr = start.year + y if month <= start.month else start.year + y - 1
            d = date(yr, month, 1)
            events.append({"id": m["id"], "activity": m["activity"], "date": d.isoformat(),
                           "month": f"{pycal.month_name[month]} {yr}", "service_year": y})
    events.sort(key=lambda e: (e["date"], e["id"]))
    return {"commissioning_basis": basis, "commissioned": start.isoformat(), "years": years,
            "years_basis": "M26 design life" if life and years == life else "requested / "
                           "default 10-year horizon", "events": events,
            "unscheduled": unscheduled,
            "notice": "Preliminary maintenance calendar; the maintaining agency fixes actual "
                      "dates, scope and inspections."}


def to_ics(plan: ExecutionPlan, cal: dict) -> str:
    now = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//JALNIVA//Maintenance plan//EN",
             "CALSCALE:GREGORIAN"]
    for e in cal["events"]:
        d = date.fromisoformat(e["date"])
        lines += ["BEGIN:VEVENT", f"UID:{plan.id}-{e['id']}-{e['date']}@jalniva",
                  f"DTSTAMP:{now}", f"DTSTART;VALUE=DATE:{d:%Y%m%d}",
                  f"DTEND;VALUE=DATE:{d + timedelta(days=1):%Y%m%d}",
                  "SUMMARY:" + f"{plan.title}: {e['activity']}".replace(",", "\\,")
                  .replace(";", "\\;"),
                  "DESCRIPTION:Preliminary maintenance plan (JALNIVA)", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def plan_for(db: Session, project_id, design_id: uuid.UUID, boq_id: uuid.UUID | None,
             estimate_id: uuid.UUID | None) -> tuple[DesignRecord, BoqDocument,
                                                     CostEstimate | None]:
    rec = db.get(DesignRecord, design_id)
    if rec is None or rec.project_id != project_id:
        raise ValidationAppError("Design not found in this project")
    if rec.status != "concept_reviewed":
        raise ValidationAppError("An execution plan needs a concept-reviewed design")
    q = select(BoqDocument).where(BoqDocument.design_record_id == rec.id)
    if boq_id:
        q = q.where(BoqDocument.id == boq_id)
    boq = db.scalar(q.order_by(BoqDocument.updated_at.desc()).limit(1))
    if boq is None:
        raise ValidationAppError("No BOQ (M25) for this design")
    est = None
    if estimate_id:
        est = db.get(CostEstimate, estimate_id)
        if est is None or est.boq_document_id != boq.id:
            raise ValidationAppError("The cost estimate must be priced from this BOQ")
    return rec, boq, est
