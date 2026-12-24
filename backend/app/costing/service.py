"""M26 service: Schedule-of-Rates database, quotations, regional adjustments and
indicative cost estimates priced from a BOQ (M25).

Provenance rules
- A rate exists only if a person imported it from a named source (an authorised schedule
  with its order/reference and item number, or a dated quotation with its validity), or it
  comes from the bundled DEMONSTRATION set, which is labelled as such on every line.
- Verified schedules are immutable: changes go into a new version of the series.
- Every estimate run is stored (CostCalculation) with the exact inputs and resolved rates.
"""

import csv
import io
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.boq import service as boq_svc
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.costing import engine as ce
from app.models.boq import BoqDocument, BoqItem
from app.models.costing import (
    CostCalculation,
    CostEstimate,
    RateAdjustment,
    RateItem,
    RateSchedule,
)
from app.models.design import DesignRecord
from app.services import site_params

NOTICE = ("INDICATIVE COST for planning and option comparison. Not an estimate sanction, "
          "tender estimate, administrative approval or engineering certification. Rates "
          "must be checked against the authorised Schedule of Rates in force.")
DEMO_LABEL = "DEMONSTRATION — illustrative rates, not a cost estimate"
TYPES = ("government_sor", "local_quotation", "demonstration")
DEMO_FILE = Path(__file__).with_name("demo_rates.json")


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- rate schedules -------

def check_items(items: list[dict], need_ref: bool = True) -> list[dict]:
    out, seen = [], set()
    for i, it in enumerate(items):
        where = f"item {i + 1} ({it.get('code', '?')})"
        code = str(it.get("code") or "").strip()
        if not code:
            raise ValidationAppError(f"{where}: code is required")
        if code in seen:
            raise ValidationAppError(f"{where}: duplicate code")
        seen.add(code)
        if it.get("category") not in ce.RATE_CATEGORIES:
            raise ValidationAppError(f"{where}: category must be one of "
                                     f"{', '.join(ce.RATE_CATEGORIES)}")
        try:
            rate = float(it["rate"])
            unit_qty = float(it.get("unit_qty") or 1)
        except (KeyError, TypeError, ValueError) as e:
            raise ValidationAppError(f"{where}: rate must be a number") from e
        if rate < 0 or unit_qty <= 0:
            raise ValidationAppError(f"{where}: rate ≥ 0 and unit_qty > 0 required")
        if not str(it.get("unit") or "").strip():
            raise ValidationAppError(f"{where}: unit is required")
        ref = str(it.get("source_ref") or "").strip()
        if need_ref and not ref:
            raise ValidationAppError(f"{where}: source_ref (item no. / page of the source) "
                                     "is required")
        inc = it.get("includes") or []
        if isinstance(inc, str):
            inc = [x.strip() for x in inc.replace(",", ";").split(";") if x.strip()]
        if any(x not in ce.COST_CATEGORIES for x in inc):
            raise ValidationAppError(f"{where}: includes must list cost categories")
        out.append({"code": code, "description": str(it.get("description") or code)[:500],
                    "category": it["category"], "unit": str(it["unit"]).strip(),
                    "unit_qty": unit_qty, "rate": rate, "includes": inc,
                    "source_ref": ref, "notes": it.get("notes")})
    return out


def parse_upload(filename: str, data: bytes) -> list[dict]:
    """CSV or XLSX with a header row: code, description, category, unit, rate,
    [unit_qty], [includes], source_ref, [notes]."""
    name = filename.lower()
    if name.endswith(".csv"):
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    elif name.endswith(".xlsx"):
        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
        it = ws.iter_rows(values_only=True)
        head = [str(h or "").strip().lower() for h in next(it, [])]
        rows = [dict(zip(head, r, strict=False)) for r in it if any(c is not None for c in r)]
    else:
        raise ValidationAppError("Upload a .csv or .xlsx rate file")
    rows = [{str(k).strip().lower(): v for k, v in r.items() if k} for r in rows]
    if not rows:
        raise ValidationAppError("The rate file has no rows")
    return rows


def _series(name: str, authority: str, region: str) -> str:
    return " | ".join(s.strip().lower() for s in (authority, name, region))[:200]


def create_schedule(db: Session, org_id, meta: dict[str, Any], items: list[dict],
                    user_id) -> RateSchedule:
    t = meta["schedule_type"]
    src = dict(meta.get("source") or {})
    if t == "demonstration":
        raise ValidationAppError("Demonstration rates are created only from the bundled, "
                                 "labelled set (POST …/rate-schedules/demonstration)")
    if t not in TYPES:
        raise ValidationAppError(f"schedule_type must be one of {', '.join(TYPES[:2])}")
    if t == "government_sor" and not src.get("document"):
        raise ValidationAppError("An authorised schedule needs source.document (title of "
                                 "the issued schedule) and its order/reference")
    if t == "local_quotation":
        miss = [k for k in ("supplier", "quotation_date") if not src.get(k)]
        if miss or meta.get("effective_to") is None:
            raise ValidationAppError("A quotation needs source.supplier (business name), "
                                     "source.quotation_date and effective_to (validity)",
                                     details={"missing": miss})
    if meta.get("effective_to") and meta["effective_to"] < meta["effective_from"]:
        raise ValidationAppError("effective_to is before effective_from")
    rows = check_items(items)
    series = meta.get("series") or _series(meta["name"], meta["authority"], meta["region"])
    version = (db.scalar(select(func.max(RateSchedule.version)).where(
        RateSchedule.organization_id == org_id, RateSchedule.series == series)) or 0) + 1
    s = RateSchedule(organization_id=org_id, series=series, version=version,
                     name=meta["name"], schedule_type=t, authority=meta["authority"],
                     region=meta["region"], reference=meta["reference"],
                     currency=meta.get("currency") or "INR",
                     effective_from=meta["effective_from"],
                     effective_to=meta.get("effective_to"), source=src, status="draft",
                     notes=meta.get("notes"), created_by_id=user_id,
                     history=[{"at": _now().isoformat(), "by": str(user_id),
                               "action": "imported", "items": len(rows),
                               **({"file": src["file"]} if src.get("file") else {})}])
    db.add(s)
    db.flush()
    for r in rows:
        db.add(RateItem(schedule_id=s.id, **r, history=[]))
    return s


def create_demonstration(db: Session, org_id, user_id) -> RateSchedule:
    d = json.loads(DEMO_FILE.read_text())
    series = "demonstration"
    version = (db.scalar(select(func.max(RateSchedule.version)).where(
        RateSchedule.organization_id == org_id, RateSchedule.series == series)) or 0) + 1
    s = RateSchedule(organization_id=org_id, series=series, version=version, name=d["name"],
                     schedule_type="demonstration", authority=d["authority"],
                     region=d["region"], reference=d["reference"], currency="INR",
                     effective_from=date(2000, 1, 1), effective_to=None,
                     source={"document": "bundled app/costing/demo_rates.json",
                             "notice": d["notice"]},
                     status="demonstration", notes=d["notice"], created_by_id=user_id,
                     history=[{"at": _now().isoformat(), "by": str(user_id),
                               "action": "created demonstration set"}])
    db.add(s)
    db.flush()
    for r in check_items([{**i, "source_ref": "DEMONSTRATION"} for i in d["items"]]):
        db.add(RateItem(schedule_id=s.id, **r, history=[]))
    return s


def schedule_view(db: Session, s: RateSchedule, items: bool = True) -> dict[str, Any]:
    out = {"id": str(s.id), "series": s.series, "version": s.version, "name": s.name,
           "schedule_type": s.schedule_type, "authority": s.authority, "region": s.region,
           "reference": s.reference, "currency": s.currency,
           "effective_from": s.effective_from.isoformat(),
           "effective_to": s.effective_to.isoformat() if s.effective_to else None,
           "source": s.source, "status": s.status, "notes": s.notes,
           "label": DEMO_LABEL if s.schedule_type == "demonstration" else None,
           "created_by_id": str(s.created_by_id) if s.created_by_id else None,
           "created_at": s.created_at.isoformat(),
           "verified_by_id": str(s.verified_by_id) if s.verified_by_id else None,
           "verified_at": s.verified_at.isoformat() if s.verified_at else None,
           "verification_notes": s.verification_notes, "history": s.history}
    if items:
        out["items"] = [{"code": i.code, "description": i.description,
                         "category": i.category, "unit": i.unit, "unit_qty": i.unit_qty,
                         "rate": i.rate, "includes": i.includes, "source_ref": i.source_ref,
                         "notes": i.notes, "history": i.history}
                        for i in db.scalars(select(RateItem).where(
                            RateItem.schedule_id == s.id).order_by(RateItem.code))]
    return out


def edit_item(db: Session, s: RateSchedule, code: str, changes: dict, reason: str,
              user_id) -> RateItem:
    if s.status != "draft":
        raise ValidationAppError(f"A {s.status} schedule cannot be edited; create a new "
                                 "version of it")
    it = db.scalar(select(RateItem).where(RateItem.schedule_id == s.id, RateItem.code == code))
    if it is None:
        raise NotFoundError("Rate item not found")
    cur = {k: getattr(it, k) for k in ("description", "category", "unit", "unit_qty", "rate",
                                       "includes", "source_ref", "notes")}
    new = check_items([{**cur, "code": code, **changes}])[0]
    diff = {k: [cur[k], new[k]] for k in cur if cur[k] != new[k]}
    for k in diff:
        setattr(it, k, new[k])
    it.history = [*it.history, {"at": _now().isoformat(), "by": str(user_id),
                                "reason": reason, "changed": diff}]
    return it


def verify_schedule(db: Session, s: RateSchedule, user_id, notes: str) -> list[str]:
    if s.schedule_type == "demonstration":
        raise ValidationAppError("Demonstration rates can never be verified")
    if s.status != "draft":
        raise ValidationAppError(f"Only a draft schedule can be verified (this is {s.status})")
    if s.created_by_id == user_id:
        raise ForbiddenError("Rates must be verified by someone other than the importer")
    if not db.scalar(select(func.count()).select_from(RateItem).where(
            RateItem.schedule_id == s.id)):
        raise ValidationAppError("The schedule has no items")
    s.status, s.verified_by_id, s.verified_at = "verified", user_id, _now()
    s.verification_notes = notes
    superseded = []
    for old in db.scalars(select(RateSchedule).where(
            RateSchedule.organization_id == s.organization_id,
            RateSchedule.series == s.series, RateSchedule.version < s.version,
            RateSchedule.status == "verified")):
        old.status = "superseded"
        old.history = [*old.history, {"at": _now().isoformat(), "by": str(user_id),
                                      "action": f"superseded by version {s.version}"}]
        superseded.append(str(old.id))
    s.history = [*s.history, {"at": _now().isoformat(), "by": str(user_id),
                              "action": "verified", "notes": notes}]
    return superseded


def new_version(db: Session, s: RateSchedule, meta: dict, user_id) -> RateSchedule:
    if s.schedule_type == "demonstration":
        raise ValidationAppError("Demonstration rates are not versioned")
    items = [{"code": i.code, "description": i.description, "category": i.category,
              "unit": i.unit, "unit_qty": i.unit_qty, "rate": i.rate, "includes": i.includes,
              "source_ref": i.source_ref, "notes": i.notes}
             for i in db.scalars(select(RateItem).where(RateItem.schedule_id == s.id))]
    base = {"schedule_type": s.schedule_type, "name": s.name, "authority": s.authority,
            "region": s.region, "reference": s.reference, "currency": s.currency,
            "effective_from": s.effective_from, "effective_to": s.effective_to,
            "source": s.source, "notes": s.notes, "series": s.series}
    n = create_schedule(db, s.organization_id, {**base, **{k: v for k, v in meta.items()
                                                           if v is not None}},
                        items, user_id)
    n.history = [{**n.history[0], "action": f"new version from version {s.version}"}]
    return n


def check_adjustment(meta: dict) -> dict:
    if not 0 < meta["factor"] <= 10:
        raise ValidationAppError("factor must be in (0, 10]")
    if meta.get("category") and meta["category"] not in ce.RATE_CATEGORIES:
        raise ValidationAppError("Unknown category")
    if meta.get("schedule_type") and meta["schedule_type"] not in TYPES:
        raise ValidationAppError("Unknown schedule_type")
    return meta


def adjustment_view(a: RateAdjustment) -> dict:
    return {"id": str(a.id), "name": a.name, "target_region": a.target_region,
            "base_region": a.base_region, "category": a.category,
            "schedule_type": a.schedule_type, "factor": a.factor,
            "effective_from": a.effective_from.isoformat(),
            "effective_to": a.effective_to.isoformat() if a.effective_to else None,
            "source": a.source, "status": a.status,
            "verified_by_id": str(a.verified_by_id) if a.verified_by_id else None}


# ---------------------------------------------------------------- rate resolution ------

def resolve_rate(db: Session, org_id, ref: dict, on: date, region: str) -> dict[str, Any]:
    try:
        s = db.get(RateSchedule, ref["schedule_id"])
    except (KeyError, ValueError, TypeError) as e:
        raise ValidationAppError("A rate reference needs schedule_id and code") from e
    if s is None or s.organization_id != org_id:
        raise ValidationAppError(f"Rate schedule {ref.get('schedule_id')} not found")
    it = db.scalar(select(RateItem).where(RateItem.schedule_id == s.id,
                                          RateItem.code == str(ref.get("code"))))
    if it is None:
        raise ValidationAppError(f"Rate item '{ref.get('code')}' is not in schedule "
                                 f"'{s.name}' v{s.version}")
    flags = []
    if s.schedule_type == "demonstration":
        flags.append("DEMONSTRATION RATE — not a real rate")
    elif s.status == "draft":
        flags.append("rate schedule not verified")
    elif s.status == "superseded":
        flags.append("rate schedule superseded by a later version")
    if s.schedule_type != "demonstration" and not ce.effective_on(
            s.effective_from, s.effective_to, on):
        flags.append(f"not in force on the price date {on.isoformat()} "
                     f"({s.effective_from}–{s.effective_to or 'open'})")
    adjs = []
    if s.schedule_type != "demonstration":
        for a in db.scalars(select(RateAdjustment).where(
                RateAdjustment.organization_id == org_id,
                func.lower(RateAdjustment.target_region) == region.lower())
                .order_by(RateAdjustment.created_at)):
            if a.base_region and a.base_region.lower() != s.region.lower():
                continue
            if a.category and a.category != it.category:
                continue
            if a.schedule_type and a.schedule_type != s.schedule_type:
                continue
            if not ce.effective_on(a.effective_from, a.effective_to, on):
                continue
            adjs.append({"id": str(a.id), "name": a.name, "factor": a.factor,
                         "source": a.source, "status": a.status})
            if a.status != "verified":
                flags.append(f"adjustment '{a.name}' not verified")
    return {"schedule_id": str(s.id), "schedule_name": s.name, "schedule_type": s.schedule_type,
            "schedule_version": s.version, "schedule_status": s.status,
            "schedule_reference": s.reference, "authority": s.authority,
            "schedule_region": s.region, "effective_from": s.effective_from.isoformat(),
            "effective_to": s.effective_to.isoformat() if s.effective_to else None,
            "currency": s.currency, "code": it.code, "description": it.description,
            "category": it.category, "unit": it.unit, "unit_qty": it.unit_qty,
            "base_rate": it.rate, "includes": it.includes, "source_ref": it.source_ref,
            "item_revision": len(it.history), "adjustments": adjs,
            "per_unit": round(ce.adjusted(it.rate, it.unit_qty,
                                          [a["factor"] for a in adjs]), 6),
            "flags": flags}


# ---------------------------------------------------------------- estimates ------------

def check_parameters(params: dict[str, Any]) -> dict[str, dict]:
    out = {}
    for k, p in (params or {}).items():
        if k not in ce.PARAMETERS and k != "periodic_costs":
            raise ValidationAppError(f"Unknown cost parameter '{k}'",
                                     details={"known": sorted([*ce.PARAMETERS,
                                                               "periodic_costs"])})
        if not isinstance(p, dict) or p.get("value") is None or not p.get("source"):
            raise ValidationAppError(f"Parameter '{k}' needs value and source")
        if k == "periodic_costs":
            ev = p["value"]
            if not isinstance(ev, list) or any(
                    not isinstance(e, dict) or int(e.get("every_years") or 0) < 1
                    or (e.get("amount") is None) == (e.get("pct_of_capital") is None)
                    for e in ev):
                raise ValidationAppError("periodic_costs: a list of {description, "
                                         "every_years ≥ 1, amount | pct_of_capital}")
            out[k] = {"value": ev, "source": str(p["source"])}
            continue
        v = float(p["value"])
        if v < 0 or (k.endswith("_pct") and k != "contingency_pct" and v > 100):
            raise ValidationAppError(f"Parameter '{k}' is out of range")
        out[k] = {"value": v, "source": str(p["source"])}
    return out


def _unverified(item: BoqItem) -> bool:
    return item.status in ("manual", "manual_override") or any(
        "not from survey" in f for f in item.flags)


def _land_area(db: Session, est: CostEstimate, rec: DesignRecord, ln: dict):
    """(expected, high, basis) area in m², or None with the reason."""
    if ln.get("area_m2") is not None:
        a = ln["area_m2"]
        return float(a["value"]), float(a["value"]), f"supplied ({a['source']})"
    if ln.get("area_from") == "water_storage":
        if rec.candidate_site_id is None:
            return None, None, "design has no candidate site"
        ws = site_params.latest_result(db, est.project_id, "water_storage",
                                       rec.candidate_site_id)
        parcels = ((ws or {}).get("affected_land") or {}).get("parcels")
        if not parcels:
            return None, None, ("no affected parcels in the latest M21 water-storage "
                                "result (run it with cadastral parcels loaded)")
        mid = sum(p["inundated_m2"] for p in parcels)
        hi = sum(p["inundated_upper_m2"] for p in parcels)
        by = {}
        for p in parcels:
            by[p["ownership_category"] or "unknown"] = round(
                by.get(p["ownership_category"] or "unknown", 0) + p["inundated_m2"], 1)
        return mid, hi, (f"M21 water storage {ws['_result_id']}: inundated area of "
                         f"{len(parcels)} parcels (expected) to upper-range area (high); "
                         f"by ownership category {by}. Whether compensation applies to "
                         "each category is for the land authority to decide")
    return None, None, "give area_m2 {value, source} or area_from 'water_storage'"


def _refs(m: dict) -> list[dict]:
    return [m["rate"], *(m.get("alternatives") or [])] if m.get("rate") else []


def calculate(db: Session, est: CostEstimate, org_id) -> dict[str, Any]:
    boq = db.get(BoqDocument, est.boq_document_id)
    rec = db.get(DesignRecord, boq.design_record_id)
    items = list(db.scalars(select(BoqItem).where(BoqItem.document_id == boq.id)
                            .order_by(BoqItem.position, BoqItem.code)))
    known = {i.code for i in items}
    unknown = sorted(set(est.mappings) - known)
    if unknown:
        raise ValidationAppError("Mappings refer to items not in the BOQ",
                                 details={"codes": unknown})
    p = est.parameters

    def pct_for(it):
        key = "quantity_range_pct_unverified" if _unverified(it) else \
            "quantity_range_pct_surveyed"
        return (p.get(key) or {}).get("value")

    lines = []
    for it in items:
        m = est.mappings.get(it.code) or {}
        cat = m.get("cost_category") or ce.BOQ_TO_COST.get(it.category, "other")
        if cat not in ce.COST_CATEGORIES or cat == "land":
            raise ValidationAppError(f"{it.code}: cost_category must be a works category")
        rates = [resolve_rate(db, org_id, r, est.price_date, est.region) for r in _refs(m)]
        ln = ce.price_line({"code": it.code, "description": it.description, "unit": it.unit,
                            "quantity": it.quantity, "cost_category": cat,
                            "boq_status": it.status,
                            "quantity_basis": "unverified" if _unverified(it)
                            else "surveyed/computed"}, rates, pct_for(it))
        if it.flags and ln["status"] == "priced":
            ln["flags"].extend(f"BOQ: {f}" for f in it.flags)
        lines.append(ln)
    land_lines = []
    for ln in est.land:
        mid, hi, basis = _land_area(db, est, rec, ln)
        rates = [resolve_rate(db, org_id, r, est.price_date, est.region) for r in _refs(ln)]
        row = ce.price_line({"code": ln["code"], "description": ln["description"],
                             "unit": "m2", "quantity": mid, "cost_category": "land",
                             "quantity_basis": basis}, rates, None)
        if row["status"] == "priced" and hi != mid:
            row["quantity_range"] = [mid, hi]
            row["amount"]["high"] = round(hi * row["rate_range"][1], 2)
            row["flags"] = [f for f in row["flags"] if f != "quantity range not supplied"]
        if mid is None:
            row["flags"].append(basis)
        land_lines.append(row)
    cur = {r["currency"] for ln in [*lines, *land_lines] for r in
           ([ln["rate"]] if ln["rate"] else []) + ln["alternatives"]}
    if len(cur) > 1:
        raise ValidationAppError("Rates in more than one currency", details={"currencies":
                                                                             sorted(cur)})
    summary = ce.summarise(lines, land_lines, p)
    used = [r for ln in [*lines, *land_lines] if ln["status"] == "priced"
            for r in [ln["rate"], *ln["alternatives"]]]
    demo = any(r["schedule_type"] == "demonstration" for r in used)
    unverified = any(r["schedule_status"] != "verified" or
                     any(a["status"] != "verified" for a in r["adjustments"]) for r in used)
    return {"label": DEMO_LABEL if demo else
            ("UNVERIFIED RATES — indicative only" if unverified else "INDICATIVE"),
            "contains_demonstration_rates": demo, "unverified_rates": unverified,
            "currency": next(iter(cur)) if cur else None,
            "price_date": est.price_date.isoformat(), "region": est.region,
            "boq": {"id": str(boq.id), "revision": boq.revision, "status": boq.status,
                    "design_revision": boq.design_revision},
            "lines": lines, "land_lines": land_lines, **summary,
            "notice": NOTICE,
            "limitations": [
                "Quantities are preliminary (M25) and inherit its flags.",
                "Rates are those imported by users; the system holds no rate of its own "
                "except the labelled demonstration set.",
                "Low/high reflect only the supplied quantity ranges and rate alternatives; "
                "they are not statistical confidence bounds.",
                "Contingency applies to works, not land. Lifecycle values are present "
                "values at the stated real discount rate."]}


def run(db: Session, est: CostEstimate, org_id, user_id, reason: str) -> dict[str, Any]:
    result = calculate(db, est, org_id)
    est.calculation_run += 1
    est.result, est.updated_at = result, _now()
    boq = db.get(BoqDocument, est.boq_document_id)
    est.boq_revision = boq.revision
    db.add(CostCalculation(estimate_id=est.id, run=est.calculation_run, reason=reason[:200],
                           inputs={"mappings": est.mappings, "land": est.land,
                                   "parameters": est.parameters, "region": est.region,
                                   "price_date": est.price_date.isoformat(),
                                   "boq_revision": boq.revision},
                           result=result, created_by_id=user_id))
    return result


def stale_reasons(db: Session, est: CostEstimate) -> list[str]:
    out = []
    boq = db.get(BoqDocument, est.boq_document_id)
    if boq.revision != est.boq_revision:
        out.append(f"BOQ changed (revision {est.boq_revision} → {boq.revision})")
    if boq_svc.view(db, boq)["stale"]:
        out.append("the BOQ itself is stale: the design changed")
    seen = set()
    for ln in [*est.result.get("lines", []), *est.result.get("land_lines", [])]:
        for r in ([ln["rate"]] if ln.get("rate") else []) + ln.get("alternatives", []):
            key = (r["schedule_id"], r["code"])
            if key in seen:
                continue
            seen.add(key)
            s = db.get(RateSchedule, r["schedule_id"])
            it = s and db.scalar(select(RateItem).where(RateItem.schedule_id == s.id,
                                                        RateItem.code == r["code"]))
            if s is None or it is None:
                out.append(f"rate {r['code']} no longer exists")
            elif s.status != r["schedule_status"]:
                out.append(f"schedule '{s.name}' v{s.version} is now {s.status}")
            elif len(it.history) != r["item_revision"]:
                out.append(f"rate {r['code']} was edited")
    return out


def view(db: Session, est: CostEstimate) -> dict[str, Any]:
    return {"id": str(est.id), "title": est.title, "status": est.status,
            "boq_document_id": str(est.boq_document_id), "boq_revision": est.boq_revision,
            "region": est.region, "price_date": est.price_date.isoformat(),
            "mappings": est.mappings, "land": est.land, "parameters": est.parameters,
            "calculation_run": est.calculation_run, "stale": stale_reasons(db, est),
            "result": est.result,
            "review": {"reviewed_by_id": str(est.reviewed_by_id) if est.reviewed_by_id
                       else None, "reviewed_at": est.reviewed_at.isoformat()
                       if est.reviewed_at else None, "notes": est.review_notes},
            "parameter_help": ce.PARAMETERS}
