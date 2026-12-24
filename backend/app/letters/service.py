"""M30 official letter drafts from verified project records.

Every placeholder resolves to a field with a value, its source and a state:
  verified    a reviewed / officer-recorded record (reviewed design, reviewed estimate,
              officer-recorded sanction);
  recorded    project records and reference layers (project name, site code, coordinates);
  entered     typed by the drafting officer (reference no., addresses, dates);
  unverified  modelled or provisional values (storage estimate, screening, unreviewed
              estimate) — printed with a 'TO VERIFY' marker;
  missing     no record — printed as a 'MISSING: …' marker, never invented.
The system never adds a signature, seal or approval; a letter is exported as a DRAFT until
an authorised officer authorises it, and even then it is an unsigned copy.
"""

import re
import uuid
from typing import Any

from geoalchemy2.shape import to_shape
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.models.boq import BoqDocument
from app.models.costing import CostEstimate
from app.models.design import DesignRecord, DesignRevision
from app.models.documents import ProjectDocument
from app.models.execution import ExecutionPlan, ExecutionRecord
from app.models.geo import AdministrativeBoundary, CandidateSite
from app.models.project import Project
from app.services import rulesets
from app.services.site_params import latest_result

LANGS = ("en", "ta")
PH = re.compile(r"\{(\w+)\}")
STRUCT = {"check_dam": {"en": "check dam", "ta": "தடுப்பணை"},
          "farm_pond": {"en": "farm pond", "ta": "பண்ணைக் குட்டை"},
          "percolation_tank": {"en": "percolation tank", "ta": "கசிவுநீர்க் குட்டை"},
          "recharge_shaft": {"en": "recharge shaft", "ta": "நீர் செறிவூட்டும் குழி"}}
LAND = {"government": "அரசு நிலம்", "private": "தனியார் நிலம்", "community": "சமுதாய நிலம்",
        "mixed": "கலப்பு உரிமை நிலம்", "unknown": "தெரியவில்லை", "disputed": "சர்ச்சைக்குரியது",
        "forest": "வன நிலம்"}
DESIGN_KEYS = {"check_dam": [("crest_length_m", "crest length", "முகடு நீளம்", "m"),
                             ("weir_height_m", "weir height", "தடுப்பு உயரம்", "m")],
               "farm_pond": [("top_length_m", "top length", "மேல் நீளம்", "m"),
                             ("top_width_m", "top width", "மேல் அகலம்", "m"),
                             ("depth_m", "depth", "ஆழம்", "m")],
               "percolation_tank": [("embankment_length_m", "embankment length",
                                     "கரை நீளம்", "m"),
                                    ("embankment_height_m", "embankment height",
                                     "கரை உயரம்", "m")]}
INPUTS = ("reference_number", "letter_date", "sender_designation", "sender_office",
          "recipient_designation", "recipient_office", "budget_amount",
          "inspection_date_requested", "subject_text", "message_text",
          "requested_action_text", "justification_extra", "village", "taluk", "district")


def validate_templates(content: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in ("kind", "version", "labels", "fields", "types",
                                       "proposal") if k not in content]
    known = set(content.get("fields", {})) | {"proposal"}
    for tid, t in content.get("types", {}).items():
        for lang in LANGS:
            texts = [t["subject"][lang], t["request"][lang], *t["body"][lang]]
            for x in texts:
                for ph in PH.findall(x):
                    if ph not in known:
                        errs.append(f"{tid}/{lang}: unknown placeholder {ph}")
    return errs


def templates(db: Session, version: str | None = None) -> tuple[dict, dict]:
    return rulesets.resolve(db, "letter_template", version)


def inr(x: float) -> str:
    """Indian digit grouping: ₹ 12,34,567."""
    s = f"{round(x):d}"
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return "₹ " + ",".join([*parts, tail]) if parts else f"₹ {tail}"


def _f(value, source, state) -> dict:
    return {"value": value, "source": source, "state": state}


def _missing(reason: str) -> dict:
    return {"value": None, "source": reason, "state": "missing"}


def _boundary(db: Session, c: CandidateSite, levels: tuple[str, ...]) -> dict | None:
    b = db.scalar(select(AdministrativeBoundary).where(
        func.lower(AdministrativeBoundary.level).in_(levels),
        func.ST_Contains(AdministrativeBoundary.geom, c.geom)).limit(1))
    if b is None:
        return None
    return _f(b.name, f"administrative boundary layer ({b.level}"
              + (", DEMONSTRATION data)" if b.is_demo else ")"),
              "unverified" if b.is_demo else "recorded")


def resolve_fields(db: Session, project: Project, c: CandidateSite | None, lang: str,
                   inputs: dict[str, Any]) -> dict[str, dict]:
    F: dict[str, dict] = {}
    for k in INPUTS:
        v = inputs.get(k)
        if v not in (None, ""):
            F[k] = _f(str(v), "entered by the drafting officer", "entered")
    F["project_name"] = _f(project.name, "project record", "recorded")
    F["project_code"] = _f(project.code, "project record", "recorded")
    if "district" not in F:
        F["district"] = _f(project.district, "project record", "recorded") \
            if project.district else _missing("no district on the project record")
    if c is None:
        return F
    F["site_code"] = _f(c.candidate_code or str(c.id)[:8], "candidate site record",
                        "recorded")
    F["structure_label"] = _f(STRUCT.get(c.structure_type, {}).get(lang, c.structure_type),
                              "candidate site record", "recorded")
    pt = to_shape(c.geom)
    F["latitude"] = _f(f"{pt.y:.5f}", "candidate site coordinates (GIS)", "recorded")
    F["longitude"] = _f(f"{pt.x:.5f}", "candidate site coordinates (GIS)", "recorded")
    for key, levels in (("village", ("village", "revenue_village")), ("taluk", ("taluk",))):
        if key not in F:
            F[key] = _boundary(db, c, levels) or _missing(
                f"no {key} boundary contains the site; enter it with its source")
    # reviewed design
    rec = db.scalar(select(DesignRecord).where(
        DesignRecord.candidate_site_id == c.id, DesignRecord.status == "concept_reviewed")
        .order_by(DesignRecord.reviewed_at.desc()).limit(1))
    if rec is None:
        F["design_summary"] = _missing("no concept-reviewed design for this site")
    else:
        rev = db.scalar(select(DesignRevision).where(
            DesignRevision.record_id == rec.id, DesignRevision.revision == rec.current_revision))
        parts = []
        for k, en, ta, unit in DESIGN_KEYS.get(rec.structure_type, []):
            v = (rev.inputs.get(k) or {}).get("value")
            if v is not None:
                parts.append(f"{en if lang == 'en' else ta} {v:g} {unit}")
        F["design_summary"] = _f(", ".join(parts), f"design {rec.id} revision "
                                 f"{rec.current_revision} (concept reviewed)", "verified") \
            if parts else _missing("reviewed design has no main dimensions")
        est = db.scalar(select(CostEstimate).join(
            BoqDocument, BoqDocument.id == CostEstimate.boq_document_id).where(
            BoqDocument.design_record_id == rec.id).order_by(CostEstimate.updated_at.desc())
            .limit(1))
        if est is None:
            F["estimated_cost"] = _missing("no cost estimate (M26)")
        elif est.result.get("contains_demonstration_rates"):
            F["estimated_cost"] = _missing("the only estimate uses DEMONSTRATION rates")
        else:
            cap = (est.result.get("capital") or {}).get("expected")
            F["estimated_cost"] = _f(inr(cap), f"cost estimate {est.id} ({est.status})",
                                     "verified" if est.status == "reviewed" else "unverified")
        recs = list(db.scalars(select(ExecutionRecord).join(
            ExecutionPlan, ExecutionPlan.id == ExecutionRecord.plan_id).where(
            ExecutionPlan.design_record_id == rec.id, ExecutionRecord.status == "valid",
            ExecutionRecord.record_type.in_(("technical_sanction",
                                             "administrative_approval")))
            .order_by(ExecutionRecord.record_date.desc())))
        for kind in ("technical_sanction", "administrative_approval"):
            r = next((x for x in recs if x.record_type == kind), None)
            F[f"{kind}_ref"] = _f(f"{r.reference} dated {r.record_date:%d.%m.%Y}",
                                  f"officer record ({r.officer_designation})", "verified") \
                if r else _missing(f"no {kind.replace('_', ' ')} recorded (M28)")
    ws = latest_result(db, project.id, "water_storage", c.id)
    gross = ((ws or {}).get("storage") or {}).get("gross_m3")
    F["storage_m3"] = _f(f"{gross:,.0f} m³" if lang == "en" else f"{gross:,.0f} கன மீட்டர்",
                         f"M21 model estimate {ws['_result_id']}", "unverified") \
        if gross else _missing("no water-storage estimate (M21)")
    land = latest_result(db, project.id, "land_analysis", c.id)
    if land and land.get("land_status"):
        s = land["land_status"]
        F["land_status"] = _f(s.replace("_", " ") if lang == "en" else LAND.get(s, s),
                              f"M17 land analysis {land['_result_id']}", "unverified")
    else:
        F["land_status"] = _missing("no land analysis (M17)")
    env = latest_result(db, project.id, "environmental_screening", c.id)
    if env and env.get("risk_score") is not None:
        blocking = env.get("blocking")
        txt = (f"risk score {env['risk_score']:.2f}"
               + (", blocking constraint present" if blocking else ", no blocking constraint")
               if lang == "en" else f"இடர் மதிப்பெண் {env['risk_score']:.2f}"
               + (", தடுக்கும் கட்டுப்பாடு உள்ளது" if blocking
                  else ", தடுக்கும் கட்டுப்பாடு இல்லை"))
        F["environmental_summary"] = _f(txt, f"M16 screening {env['_result_id']}",
                                        "unverified")
    else:
        F["environmental_summary"] = _missing("no environmental screening (M16)")
    try:
        from app.api.v1.endpoints.compliance import build as compliance_build
        out, meta = compliance_build(db, project.id, [c], None, {})
        items = out[str(c.id)]["items"]
        ok = [i for i in items if i["verification"].get("status") in
              ("verified_obtained", "verified_not_required")]
        txt = (f"{len(ok)} of {len(items)} requirement(s) verified by officers"
               if lang == "en" else f"{len(items)} தேவைகளில் {len(ok)} அலுவலர்களால் "
               "சரிபார்க்கப்பட்டுள்ளன")
        F["permission_summary"] = _f(txt, f"M18 registry {meta['version']} and officer "
                                     "verifications", "recorded") if items else \
            _missing("no applicable permission requirement determined (M18)")
        rid = inputs.get("permission_rule_id")
        if rid:
            it = next((i for i in items if i["rule_id"] == rid), None)
            if it is None:
                F["permission_title"] = _missing(f"requirement {rid} not in the checklist")
            else:
                st = "verified" if it["rule_status"] == "verified" else "unverified"
                F["permission_title"] = _f(it["title"], f"M18 registry rule {rid}", st)
                F["permission_department"] = _f(it["department"], f"M18 registry rule {rid}",
                                                st)
    except ValidationAppError as e:
        F["permission_summary"] = _missing(f"permission checklist unavailable: {e.message}")
    return F


def render(content: dict, ltype: str, lang: str, F: dict[str, dict], inputs: dict,
           annexures: list[dict]) -> dict[str, Any]:
    t = content["types"][ltype]
    L = content["labels"][lang]
    names = content["fields"]
    used: set[str] = set()

    def spans(text: str) -> list[dict]:
        out, pos = [], 0
        for m in PH.finditer(text):
            if m.start() > pos:
                out.append({"text": text[pos:m.start()]})
            k = m.group(1)
            if k == "proposal":
                out += spans(content["proposal"][lang])
            else:
                used.add(k)
                f = F.get(k) or _missing("not available")
                label = names.get(k, {}).get(lang, k)
                if f["state"] == "missing":
                    out.append({"text": f"[{L['missing']}: {label}]", "mark": "missing",
                                "field": k})
                elif f["state"] == "unverified":
                    out.append({"text": f"{f['value']} [{L['to_verify']}]",
                                "mark": "unverified", "field": k})
                else:
                    out.append({"text": f["value"], "field": k})
            pos = m.end()
        if pos < len(text):
            out.append({"text": text[pos:]})
        return out

    hdr = {k: spans("{" + k + "}") for k in content["header_fields"]}
    body = [spans(p) for p in t["body"][lang]]
    if inputs.get("justification_extra"):
        body.append(spans("{justification_extra}"))
    blocks = {"from": [hdr["sender_designation"], hdr["sender_office"]],
              "to": [hdr["recipient_designation"], hdr["recipient_office"]],
              "reference": hdr["reference_number"], "date": hdr["letter_date"],
              "subject": spans(t["subject"][lang]),
              "references": [[{"text": r}] for r in inputs.get("references") or []],
              "salutation": L["salutation"], "body": body,
              "request": spans(t["request"][lang]),
              "annexures": [[{"text": a["text"]}] for a in annexures],
              "closing": L["closing"], "signature": L["signature"],
              "signature_designation": hdr["sender_designation"],
              "copy_to": [[{"text": x}] for x in inputs.get("copy_to") or []],
              "labels": L}
    missing = sorted({k for k in used | set(content["header_fields"])
                      if (F.get(k) or {"state": "missing"})["state"] == "missing"})
    unverified = sorted({k for k in used if (F.get(k) or {}).get("state") == "unverified"})
    return {"blocks": blocks, "missing_fields": missing, "unverified_fields": unverified,
            "fields_used": sorted(used)}


def annexure_list(db: Session, content: dict, project_id, role, ids: list[str], ltype: str,
                  can_read) -> tuple[list[dict], list[dict]]:
    org = rulesets.resolve(db, "document_organizer", None)[0]
    names = {t["id"]: t["name"] for t in org["doc_types"]}
    chosen = []
    for i, did in enumerate(ids, start=1):
        d = db.get(ProjectDocument, uuid.UUID(str(did)))
        if d is None or d.project_id != project_id or d.status != "active" or \
                not can_read(role, d):
            raise ValidationAppError(f"Annexure document {did} not found")
        from app.documents.service import current
        v = current(db, d)
        chosen.append({"id": str(d.id), "doc_type": d.doc_type, "version": v.version,
                       "sha256": v.sha256,
                       "text": f"{i}. {d.title} (v{v.version}, SHA-256 {v.sha256[:12]}…)"})
    have = {a["doc_type"] for a in chosen}
    suggested = content["types"][ltype]["annexures"]
    missing = [{"doc_type": t, "name": names.get(t, t)} for t in suggested if t not in have]
    return chosen, missing
