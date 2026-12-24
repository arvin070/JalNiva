"""M25 BOQ service: generate from a reviewed design, recalculate on design change, keep
manual entries and overrides (flagged for re-check), and export CSV / Excel / PDF."""

import csv
import io
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.boq import engine as be
from app.core.exceptions import ValidationAppError
from app.models.boq import BoqDocument, BoqItem
from app.models.design import DesignRecord, DesignRevision
from app.services import rulesets

STATUS_ORDER = ("computed", "manual", "manual_override", "missing_input", "manual_required",
                "not_applicable", "invalid")


def _reviewed_revision(db: Session, rec: DesignRecord) -> DesignRevision:
    if rec.status != "concept_reviewed":
        raise ValidationAppError("A BOQ is generated only from a design in status "
                                 f"'concept_reviewed' (this design is '{rec.status}')")
    return db.scalar(select(DesignRevision).where(DesignRevision.record_id == rec.id,
                                                  DesignRevision.revision ==
                                                  rec.current_revision))


def template_items(db, version: str | None, structure: str) -> tuple[list[dict], dict, dict]:
    content, meta = rulesets.resolve(db, "boq_template", version)
    items = content["templates"].get(structure)
    if items is None:
        raise ValidationAppError(f"No BOQ template for {structure}")
    return items, content, meta


def check_parameters(content: dict, params: dict[str, Any]) -> dict[str, dict]:
    out = {}
    for k, p in (params or {}).items():
        if k not in content["parameters"]:
            raise ValidationAppError(f"Unknown BOQ parameter '{k}'",
                                     details={"known": sorted(content["parameters"])})
        if not isinstance(p, dict) or p.get("value") is None or not p.get("source"):
            raise ValidationAppError(f"Parameter '{k}' needs value and source")
        out[k] = {"value": float(p["value"]), "source": str(p["source"])}
    return out


def recompute(db: Session, doc: BoqDocument, rec: DesignRecord, user_id) -> dict[str, Any]:
    """(Re)build template rows; manual items are kept, overrides kept but flagged when the
    computed value underneath them changed."""
    rev = _reviewed_revision(db, rec)
    items, content, _ = template_items(db, doc.template_version, rec.structure_type)
    env, src = be.design_env(rev.inputs, rev.derived)
    rows = be.compute(items, env, src, doc.parameters, rev.inputs, rev.derived)
    existing = {i.code: i for i in db.scalars(select(BoqItem).where(
        BoqItem.document_id == doc.id))}
    changed = {}
    for pos, r in enumerate(rows):
        it = existing.pop(r["code"], None)
        if it is None:
            it = BoqItem(document_id=doc.id, code=r["code"])
            db.add(it)
        old = it.computed_quantity
        it.category, it.description, it.unit = r["category"], r["description"], r["unit"]
        it.formula, it.computed_quantity = r["formula"], r["quantity"]
        it.inputs_used, it.missing = r["inputs_used"], r["missing"]
        it.flags, it.assumptions, it.position = list(r["flags"]), r["assumptions"], pos
        if old != r["quantity"]:
            changed[r["code"]] = [old, r["quantity"]]
        if it.override:
            it.quantity, it.status = it.override["quantity"], "manual_override"
            if old != r["quantity"]:
                it.flags.append("computed value changed since the override: re-check")
        elif r["status"] == "manual_required" and it.quantity is not None and \
                it.source == "manual_entry":
            it.status = "manual"
            it.flags = [x for x in it.flags if x != "quantity must be entered manually"]
        else:
            it.quantity, it.status = r["quantity"], r["status"]
    for code, it in existing.items():  # items no longer in the template
        if it.source == "manual":
            continue
        db.delete(it)
        changed[code] = [it.computed_quantity, None]
    doc.design_revision = rev.revision
    doc.updated_at = datetime.now(UTC)
    doc.history = [*doc.history, {"revision": doc.revision, "design_revision": rev.revision,
                                  "at": doc.updated_at.isoformat(), "by": str(user_id),
                                  "changed": changed}]
    return changed


def view(db: Session, doc: BoqDocument) -> dict[str, Any]:
    rec = db.get(DesignRecord, doc.design_record_id)
    items = list(db.scalars(select(BoqItem).where(BoqItem.document_id == doc.id)
                            .order_by(BoqItem.position, BoqItem.code)))
    _, content, meta = template_items(db, doc.template_version, rec.structure_type)
    stale = rec.current_revision != doc.design_revision or rec.status != "concept_reviewed"
    rows = []
    for i in items:
        rate = doc.rates.get(i.code)
        amount = round(i.quantity * rate["value"], 2) if rate and i.quantity is not None \
            else None
        rows.append({"code": i.code, "category": i.category, "description": i.description,
                     "unit": i.unit, "quantity": i.quantity,
                     "computed_quantity": i.computed_quantity, "status": i.status,
                     "source": i.source, "formula": i.formula, "inputs_used": i.inputs_used,
                     "missing": i.missing, "flags": i.flags, "assumptions": i.assumptions,
                     "override": i.override, "notes": i.notes,
                     "rate": rate, "amount": amount,
                     "verified": doc.status == "reviewed" and i.status in ("computed",
                                                                           "manual",
                                                                           "manual_override")
                     and not i.flags})
    flagged = [r["code"] for r in rows if r["status"] in ("missing_input", "manual_required",
                                                          "invalid") or r["flags"]]
    missing_params = sorted({m for r in rows for m in r["missing"]
                             if m in content["parameters"]})
    return {"id": str(doc.id), "title": doc.title, "status": doc.status,
            "revision": doc.revision, "design_record_id": str(doc.design_record_id),
            "design_revision": doc.design_revision, "design_current_revision":
            rec.current_revision, "design_status": rec.status, "stale": stale,
            "template_version": doc.template_version, "template_status": meta["status"],
            "parameters": doc.parameters, "rates": doc.rates, "items": rows,
            "summary": {"items": len(rows),
                        "by_status": {s: sum(1 for r in rows if r["status"] == s)
                                      for s in STATUS_ORDER if any(r["status"] == s
                                                                   for r in rows)},
                        "flagged_items": flagged, "missing_parameters": missing_params,
                        "unverified": doc.status != "reviewed",
                        "amount_total": round(sum(r["amount"] for r in rows
                                                  if r["amount"] is not None), 2)
                        if doc.rates else None},
            "review": {"reviewed_by_id": str(doc.reviewed_by_id) if doc.reviewed_by_id
                       else None, "reviewed_at": doc.reviewed_at.isoformat()
                       if doc.reviewed_at else None, "notes": doc.review_notes},
            "history": doc.history, "notice": content["notice"]}


COLUMNS = ("code", "category", "description", "unit", "quantity", "status", "formula",
           "rate", "amount", "flags")


def _cells(r: dict) -> list:
    return [r["code"], r["category"], r["description"], r["unit"], r["quantity"], r["status"],
            r["formula"] or "manual", (r["rate"] or {}).get("value"), r["amount"],
            "; ".join(r["flags"] + ([f"missing: {', '.join(r['missing'])}"]
                                    if r["missing"] else []))]


def to_csv(v: dict) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([f"# {v['notice']}"])
    w.writerow([f"# {v['title']} — BOQ revision {v['revision']}, design revision "
                f"{v['design_revision']}, status {v['status']}"
                + (" — STALE: design changed" if v["stale"] else "")])
    w.writerow(COLUMNS)
    for r in v["items"]:
        w.writerow(_cells(r))
    return buf.getvalue().encode()


def to_xlsx(v: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "BOQ"
    ws.append([v["notice"]])
    ws["A1"].font = Font(bold=True, color="9C2A1A")
    ws.append([f"{v['title']} · BOQ revision {v['revision']} · design revision "
               f"{v['design_revision']} · status {v['status']}"
               + (" · STALE: design changed" if v["stale"] else "")])
    ws.append([])
    ws.append(list(COLUMNS))
    for c in ws[4]:
        c.font = Font(bold=True)
    flag = PatternFill("solid", fgColor="FFF2CC")
    for r in v["items"]:
        ws.append(_cells(r))
        if r["status"] != "computed" or r["flags"]:
            for c in ws[ws.max_row]:
                c.fill = flag
    for col, width in zip("ABCDEFGHIJ", (8, 22, 48, 12, 12, 16, 60, 10, 12, 50), strict=False):
        ws.column_dimensions[col].width = width
    src = wb.create_sheet("Inputs")
    src.append(["code", "input", "value", "source"])
    for r in v["items"]:
        for k, i in r["inputs_used"].items():
            src.append([r["code"], k, i["value"], i["source"]])
    par = wb.create_sheet("Parameters")
    par.append(["parameter", "value", "source"])
    for k, p in v["parameters"].items():
        par.append([k, p["value"], p["source"]])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _latin(s: Any) -> str:
    return str(s if s is not None else "").replace("—", "-").replace("·", "-").replace(
        "→", "->").encode("latin-1", "replace").decode("latin-1")


def to_pdf(v: dict) -> bytes:
    from fpdf import FPDF
    pdf = FPDF(orientation="L", format="A4")
    pdf.set_auto_page_break(True, 12)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 7, _latin(f"Preliminary BOQ - {v['title']}"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(156, 42, 26)
    pdf.multi_cell(0, 4, _latin(v["notice"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.multi_cell(0, 4, _latin(
        f"BOQ revision {v['revision']}; design revision {v['design_revision']}; status "
        f"{v['status']}; template {v['template_version']} ({v['template_status']})"
        + ("; STALE: design changed since this BOQ" if v["stale"] else "")),
        new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    widths = (14, 34, 92, 20, 22, 30, 65)
    pdf.set_font("Helvetica", "B", 8)
    for h, w in zip(("Code", "Category", "Description", "Unit", "Quantity", "Status",
                     "Flags"), widths, strict=False):
        pdf.cell(w, 6, h, border=1)
    pdf.ln()
    pdf.set_font("Helvetica", "", 7)
    for r in v["items"]:
        flags = "; ".join(r["flags"] + ([f"missing: {', '.join(r['missing'])}"]
                                        if r["missing"] else []))
        vals = (r["code"], r["category"], r["description"][:70], r["unit"],
                "" if r["quantity"] is None else f"{r['quantity']:,.3f}", r["status"],
                flags[:60])
        for val, w in zip(vals, widths, strict=False):
            pdf.cell(w, 5, _latin(val), border=1)
        pdf.ln()
    if v["summary"]["missing_parameters"]:
        pdf.ln(2)
        pdf.multi_cell(0, 4, _latin("Parameters still to be supplied with a source: "
                                    + ", ".join(v["summary"]["missing_parameters"])),
                       new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
