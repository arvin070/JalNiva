"""M32 DPR compiler: assembles the 19 sections from stored project records.

Each section is a list of blocks (para, kv, table, list, warning, gap, image) plus the
records it cites. Nothing is computed afresh here: values come from the stored results of
earlier modules, labelled with their source, and anything absent is written as a gap
("Not available: …") instead of being estimated. Values priced with demonstration rates or
derived from demonstration datasets are labelled as such.
"""

import io
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from geoalchemy2.shape import to_shape
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.core.permissions import OVERSIGHT_ROLES
from app.documents import service as docs
from app.ingest.storage import ObjectStore
from app.letters.service import inr
from app.models.auth import Role
from app.models.boq import BoqDocument, BoqItem
from app.models.costing import CostEstimate
from app.models.design import DesignRecord, DesignRevision
from app.models.execution import ExecutionPlan
from app.models.geo import AdministrativeBoundary, CandidateSite, Dataset
from app.models.hydro import AnalysisResult
from app.models.permits import PermitCase
from app.models.project import Project
from app.services.site_params import latest_result

SECTIONS = (
    ("executive_summary", "Executive summary"),
    ("objectives", "Project objectives"),
    ("location", "Location and administrative details"),
    ("gis", "GIS analysis"),
    ("hydrology", "Watershed and hydrological assessment"),
    ("site_selection", "Site selection justification"),
    ("alternatives", "Alternative locations"),
    ("land", "Land ownership"),
    ("environment", "Environmental risks"),
    ("design", "Preliminary engineering design"),
    ("model_3d", "3D model illustrations"),
    ("cost", "BOQ and cost estimates"),
    ("budget", "Budget optimization"),
    ("schedule", "Execution schedule"),
    ("permissions", "Permission checklist"),
    ("benefits", "Expected benefits"),
    ("maintenance", "Maintenance plan"),
    ("data_sources", "Data sources and limitations"),
    ("annexures", "Annexures"),
)
STRUCT = {"check_dam": "Check dam", "farm_pond": "Farm pond",
          "percolation_tank": "Percolation tank", "recharge_shaft": "Recharge shaft"}


def para(t: str) -> dict:
    return {"type": "para", "text": t}


def gap(t: str) -> dict:
    return {"type": "gap", "text": f"Not available: {t}"}


def warn(t: str) -> dict:
    return {"type": "warning", "text": t}


def kv(rows: list[tuple[str, Any]]) -> dict:
    return {"type": "kv", "rows": [[k, "—" if v is None else str(v)] for k, v in rows]}


def table(cols: list[str], rows: list[list[Any]]) -> dict:
    return {"type": "table", "columns": cols,
            "rows": [["—" if v is None else str(v) for v in r] for r in rows]}


def bullets(items: list[str]) -> dict:
    return {"type": "list", "items": items}


def recharge_txt(ws: dict) -> str | None:
    r = (ws.get("estimated_recharge") or {}).get("range_m3")
    return f"{r[0]:,.0f}–{r[1]:,.0f}" if r else None


def _n(x: Any, nd: int = 0) -> str:
    return "—" if x is None else f"{x:,.{nd}f}"


class Ctx:
    def __init__(self, db: Session, store: ObjectStore, project: Project, role: Role,
                 scope: str, cands: list[CandidateSite], inputs: dict, label: str,
                 projects: list[Project]):
        self.db, self.store, self.project, self.role = db, store, project, role
        self.scope, self.cands, self.inputs, self.label = scope, cands, inputs, label
        self.projects = projects
        self.sources: dict[str, set[str]] = {}
        self.cur = ""

    def cite(self, s: str) -> None:
        self.sources.setdefault(self.cur, set()).add(s)

    def latest(self, kind: str, c: CandidateSite) -> dict | None:
        r = latest_result(self.db, c.project_id, kind, c.id)
        if r:
            self.cite(f"{kind} result {r['_result_id']}")
        return r

    def code(self, c: CandidateSite) -> str:
        return c.candidate_code or str(c.id)[:8]


# --------------------------------------------------------------------------- per-site data

def reviewed_design(db: Session, c: CandidateSite):
    rec = db.scalar(select(DesignRecord).where(
        DesignRecord.candidate_site_id == c.id, DesignRecord.status == "concept_reviewed")
        .order_by(DesignRecord.reviewed_at.desc()).limit(1))
    if rec is None:
        return None, None
    rev = db.scalar(select(DesignRevision).where(DesignRevision.record_id == rec.id,
                                                 DesignRevision.revision ==
                                                 rec.current_revision))
    return rec, rev


def estimate_for(db: Session, rec) -> tuple[CostEstimate | None, BoqDocument | None]:
    if rec is None:
        return None, None
    boq = db.scalar(select(BoqDocument).where(BoqDocument.design_record_id == rec.id)
                    .order_by(BoqDocument.updated_at.desc()).limit(1))
    est = db.scalar(select(CostEstimate).where(CostEstimate.boq_document_id == boq.id)
                    .order_by(CostEstimate.updated_at.desc()).limit(1)) if boq else None
    return est, boq


def capital(est: CostEstimate | None) -> tuple[float | None, bool]:
    if est is None:
        return None, False
    cap = (est.result.get("capital") or {}).get("expected")
    return cap, bool(est.result.get("contains_demonstration_rates"))


# --------------------------------------------------------------------------- sections

def s_objectives(x: Ctx) -> list[dict]:
    obj = x.inputs.get("objectives")
    out = []
    if x.project.description:
        x.cite("project record")
        out.append(para(x.project.description))
    if obj:
        x.cite(f"entered by the report author ({obj.get('source', 'source not stated')})")
        out.append(bullets(list(obj.get("items") or [])))
    if not out:
        out.append(gap("project objectives have not been entered; add them to the report "
                       "inputs with their source"))
    return out


def s_location(x: Ctx) -> list[dict]:
    p = x.project
    x.cite("project record")
    rows = [("Project", f"{p.name} ({p.code})"), ("District", p.district),
            ("State", p.state), ("Report scope", x.label),
            ("Coordinate system (metric)", f"EPSG:{p.metric_crs_epsg}"
             if p.metric_crs_epsg else None)]
    out = [kv(rows)]
    srows = []
    for c in x.cands:
        pt = to_shape(c.geom)
        b = {r.level.lower(): r for r in x.db.scalars(
            select(AdministrativeBoundary).join(CandidateSite, CandidateSite.id == c.id)
            .where(func.ST_Contains(AdministrativeBoundary.geom, CandidateSite.geom)))}
        vil, tal = b.get("village") or b.get("revenue_village"), b.get("taluk")
        if vil or tal:
            x.cite("administrative boundary layer")
        srows.append([x.code(c), STRUCT.get(c.structure_type, c.structure_type),
                      f"{pt.y:.5f}", f"{pt.x:.5f}",
                      (vil.name + (" (demo layer)" if vil.is_demo else "")) if vil else None,
                      (tal.name + (" (demo layer)" if tal.is_demo else "")) if tal else None])
    if srows:
        x.cite("candidate site records")
        out.append(table(["Site", "Structure", "Latitude", "Longitude", "Village", "Taluk"],
                         srows))
        if any(r[4] is None for r in srows):
            out.append(gap("village/taluk for some sites: no administrative boundary layer "
                           "covers them"))
    else:
        out.append(gap("no candidate sites in this scope"))
    return out


def s_gis(x: Ctx) -> list[dict]:
    ids = [p.id for p in x.projects]
    ds = list(x.db.scalars(select(Dataset).where(Dataset.project_id.in_(ids))))
    out = []
    if ds:
        x.cite("dataset catalogue")
        out.append(table(["Dataset", "Kind", "Source", "Licence", "Demonstration"],
                         [[d.name, d.kind, d.source_name, d.license, "yes" if d.is_demo
                           else "no"] for d in ds]))
    else:
        out.append(gap("no project datasets are registered"))
    kinds = Counter(r for r in x.db.scalars(select(AnalysisResult.kind).where(
        AnalysisResult.project_id.in_(ids))))
    if kinds:
        x.cite("stored analysis results")
        out.append(table(["Analysis", "Runs stored"], [[k, v] for k, v in sorted(kinds.items())]))
    gen = Counter(c.method for c in x.cands)
    if gen:
        out.append(para("Candidate sites in this scope by generation method: " +
                        ", ".join(f"{k} {v}" for k, v in sorted(gen.items())) + "."))
    if any(c.is_demo for c in x.cands):
        out.append(warn("Some candidate sites are DEMONSTRATION records."))
    return out


def s_hydrology(x: Ctx) -> list[dict]:
    ids = [p.id for p in x.projects]
    run = x.db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id.in_(ids),
        AnalysisResult.kind.in_(("runoff_seasonal", "runoff_season")))
        .order_by(AnalysisResult.created_at.desc()).limit(1))
    out = []
    if run:
        x.cite(f"runoff_seasonal result {run.id}")
        agg = run.result.get("aggregate") or {}
        mm = agg.get("runoff_mm") or {}
        out.append(kv([("Season", (run.result.get("rainfall") or {}).get("season")),
                       ("Catchment area (km²)", agg.get("area_km2")),
                       ("Median runoff (mm)", mm.get("median")),
                       ("Dependable (75%) runoff (mm)", mm.get("dependable_75pct")),
                       ("Dry-year runoff (mm)", mm.get("dry")),
                       ("Heavy-year runoff (mm)", mm.get("heavy"))]))
        for w in run.result.get("warnings") or []:
            out.append(warn(str(w)))
    else:
        out.append(gap("no seasonal runoff analysis (M09) has been stored"))
    rows = []
    for c in x.cands:
        ws = x.latest("water_storage", c)
        if ws:
            st = ws.get("storage") or {}
            rows.append([x.code(c), _n(st.get("gross_m3")), _n(st.get("dead_m3")),
                         recharge_txt(ws) or "not estimated"])
            for lim in ws.get("limitations") or []:
                if "DEMONSTRATION" in lim:
                    out.append(warn(f"{x.code(c)}: {lim}"))
    if rows:
        out.append(table(["Site", "Gross storage (m³)", "Dead storage (m³)",
                          "Seasonal recharge range (m³)"], rows))
        out.append(para("Storage and recharge are model estimates from the DEM and design "
                        "(M21) and must be confirmed by survey."))
    else:
        out.append(gap("no water storage estimate (M21) for sites in this scope"))
    return out


def s_site_selection(x: Ctx) -> list[dict]:
    rows, out = [], []
    for c in x.cands:
        f = x.latest("feasibility_decision", c)
        rec = x.latest("structure_recommendation", c)
        rows.append([x.code(c), STRUCT.get(c.structure_type, c.structure_type),
                     _n(c.suitability_score, 1), (f or {}).get("status"),
                     ", ".join((rec or {}).get("suitable_alternatives") or []) or None])
    ids = [p.id for p in x.projects]
    rank = x.db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id.in_(ids), AnalysisResult.kind.in_(("site_ranking", "mcda")))
        .order_by(AnalysisResult.created_at.desc()).limit(1))
    if rank:
        x.cite(f"{rank.kind} result {rank.id}")
        pos = {r["candidate_id"]: r for r in rank.result.get("ranking", [])}
        for r, c in zip(rows, x.cands, strict=True):
            p = pos.get(str(c.id))
            r.append(f"{p['rank']} (score {p.get('score')})" if p else "not ranked")
    else:
        for r in rows:
            r.append(None)
    if rows:
        out.append(table(["Site", "Structure", "Suitability score", "Feasibility decision",
                          "Suitable structures", "Rank"], rows))
    if not rank:
        out.append(gap("no ranking (M13/M14) has been stored"))
    if all(r[3] is None for r in rows):
        out.append(gap("no feasibility decision (M19) for these sites"))
    out.append(para("Rankings are decision support. Each site still needs field verification "
                    "and an engineer's judgement before selection."))
    return out


def s_alternatives(x: Ctx) -> list[dict]:
    if x.scope != "site":
        others = []
    else:
        c = x.cands[0]
        here = aliased(CandidateSite)
        others = list(x.db.scalars(select(CandidateSite).join(here, here.id == c.id).where(
            CandidateSite.project_id == c.project_id, CandidateSite.id != c.id,
            func.ST_DWithin(func.Geography(CandidateSite.geom), func.Geography(here.geom),
                            3000)).order_by(CandidateSite.candidate_code).limit(10)))
    out = []
    pool = others if x.scope == "site" else x.cands
    ids = [p.id for p in x.projects]
    rank = x.db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id.in_(ids), AnalysisResult.kind == "site_ranking")
        .order_by(AnalysisResult.created_at.desc()).limit(1))
    rejected = {r["candidate_id"]: r.get("rejection_reasons") for r in
                (rank.result.get("not_ranked", []) if rank else [])}
    rows = [[x.code(o), STRUCT.get(o.structure_type, o.structure_type),
             _n(o.suitability_score, 1), "; ".join(rejected.get(str(o.id)) or []) or None]
            for o in pool]
    if rows:
        x.cite("candidate site records")
        out.append(table(["Alternative", "Structure", "Suitability score",
                          "Reasons not ranked"], rows))
    else:
        out.append(gap("no alternative candidate within 3 km" if x.scope == "site"
                       else "no candidates"))
    return out


def s_land(x: Ctx) -> list[dict]:
    rows = []
    for c in x.cands:
        la = x.latest("land_analysis", c)
        if la:
            cats = sorted({p.get("ownership_category") for p in la.get("parcels", [])} - {None})
            rows.append([x.code(c), la.get("land_status"), ", ".join(cats) or None,
                         la.get("land_feasibility")])
        else:
            rows.append([x.code(c), None, None, None])
    out = [table(["Site", "Land status", "Ownership categories", "Land feasibility"], rows)]
    if any(r[1] is None for r in rows):
        out.append(gap("land analysis (M17) for some sites"))
    out.append(para("Ownership is taken from the parcel layer as loaded; it is not a title "
                    "verification. Revenue records must be checked before any commitment."))
    return out


def s_environment(x: Ctx) -> list[dict]:
    rows = []
    for c in x.cands:
        e = x.latest("environmental_screening", c)
        h = x.latest("hazard_screening", c)
        rows.append([x.code(c), _n((e or {}).get("risk_score"), 2) if e else None,
                     ("yes" if e.get("blocking") else "no") if e else None,
                     ", ".join(sorted({i.get("category") for i in (e or {}).get(
                         "intersections", [])} - {None})) or None,
                     ", ".join((e or {}).get("not_screened_categories") or []) or None,
                     (h or {}).get("overall_level") or (h or {}).get("level")])
    out = [table(["Site", "Risk score", "Blocking constraint", "Overlaps",
                  "Layers not screened", "Hazard level"], rows)]
    if any(r[1] is None for r in rows):
        out.append(gap("environmental screening (M16) for some sites"))
    return out


def s_design(x: Ctx) -> list[dict]:
    out = []
    for c in x.cands:
        rec, rev = reviewed_design(x.db, c)
        if rec is None:
            out.append(gap(f"{x.code(c)}: no concept-reviewed design (M20)"))
            continue
        x.cite(f"design {rec.id} revision {rec.current_revision}")
        rows = [(k.replace("_", " "), f"{v.get('value')} {v.get('unit') or ''}".strip())
                for k, v in sorted((rev.inputs or {}).items())
                if isinstance(v, dict) and isinstance(v.get("value"), (int, float, str))]
        out.append(para(f"{x.code(c)} — {STRUCT.get(rec.structure_type, rec.structure_type)}"
                        f", design status: {rec.status}"))
        out.append(kv(rows[:30]))
    out.append(para("Designs are conceptual. Structural safety must be certified by a "
                    "qualified engineer; this report does not certify it."))
    return out


def s_model_3d(x: Ctx) -> list[dict]:
    from app.physical import miniature as mini
    out = []
    for c in x.cands[:6]:
        try:
            m = mini.build(x.db, x.store, c.project_id, c.id, {})
            png = mini.preview_png(m["top_mm"], m["parts"], m["dx"], m["meta"])
        except Exception as exc:  # noqa: BLE001 — any missing input means no figure
            out.append(gap(f"{x.code(c)}: 3D illustration could not be produced "
                           f"({type(exc).__name__}: {str(exc)[:160]})"))
            continue
        obj = x.store.put_stream(io.BytesIO(png), f"dpr_3d_{x.code(c)}.png", 20 * 2 ** 20,
                                 area="processed")
        x.cite(f"3D miniature model of {x.code(c)} (M24)")
        out.append({"type": "image", "uri": x.store.uri(obj), "sha256": obj.sha256,
                    "caption": f"{x.code(c)}: conceptual 3D terrain model with structure "
                               "outline (illustration only, not a survey)"})
    if not x.cands:
        out.append(gap("no sites"))
    return out


def s_cost(x: Ctx) -> list[dict]:
    rows, total, demo, out = [], 0.0, False, []
    for c in x.cands:
        rec, _ = reviewed_design(x.db, c)
        est, boq = estimate_for(x.db, rec)
        if boq:
            x.cite(f"BOQ {boq.id} revision {boq.revision} ({boq.status})")
        if est is None:
            rows.append([x.code(c), boq.status if boq else None, None, None, None, None])
            continue
        x.cite(f"cost estimate {est.id} ({est.status})")
        cap = est.result.get("capital") or {}
        d = bool(est.result.get("contains_demonstration_rates"))
        demo |= d
        if cap.get("expected") is not None:
            total += cap["expected"]
        rows.append([x.code(c), boq.status if boq else None, est.status,
                     inr(cap["low"]) if cap.get("low") is not None else None,
                     inr(cap["expected"]) if cap.get("expected") is not None else None,
                     inr(cap["high"]) if cap.get("high") is not None else None])
        if d:
            rows[-1][2] += " (DEMONSTRATION rates)"
    out.append(table(["Site", "BOQ status", "Estimate status", "Capital low", "Expected",
                      "High"], rows))
    if total:
        out.append(para(f"Sum of expected capital costs in this scope: {inr(total)}."))
    if demo:
        out.append(warn("One or more estimates use DEMONSTRATION rates. These figures are "
                        "illustrative and must not be used for sanction."))
    if any(r[2] is None for r in rows):
        out.append(gap("cost estimate (M26) for some sites"))
    if x.scope == "site" and x.cands:
        rec, _ = reviewed_design(x.db, x.cands[0])
        _, boq = estimate_for(x.db, rec)
        if boq:
            items = list(x.db.scalars(select(BoqItem).where(BoqItem.document_id == boq.id)
                                      .order_by(BoqItem.position)))
            out.append(table(["Code", "Item", "Unit", "Quantity", "Status"],
                             [[i.code, i.description[:80], i.unit, _n(i.quantity, 2)
                               if i.quantity is not None else None, i.status] for i in items]))
    return out


def s_budget(x: Ctx) -> list[dict]:
    ids = [p.id for p in x.projects]
    r = x.db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id.in_(ids), AnalysisResult.kind == "portfolio_optimization")
        .order_by(AnalysisResult.created_at.desc()).limit(1))
    if r is None:
        return [gap("no budget optimisation run (M27)")]
    x.cite(f"portfolio_optimization result {r.id}")
    out = []
    b = r.result.get("budget") or {}
    out.append(kv([("Budget", inr(b["value"]) if isinstance(b, dict) and b.get("value")
                    else None), ("Budget source", b.get("source") if isinstance(b, dict)
                                 else None)]))
    rows = []
    for name, p in (r.result.get("portfolios") or {}).items():
        rows.append([name, p.get("sites"), inr(p["total_cost"]) if p.get("total_cost") else None,
                     _n(p.get("water_conserved_m3")), _n(p.get("households_covered")),
                     inr(p["remaining_budget"]) if p.get("remaining_budget") is not None
                     else None, p.get("solver_status") or p.get("status")])
    if rows:
        out.append(table(["Portfolio", "Sites", "Capital cost", "Water conserved (m³)",
                          "Households", "Remaining budget", "Solver status"], rows))
    elif r.result.get("error"):
        out.append(gap(f"the latest optimisation found no portfolio: {r.result['error']}"))
    if r.result.get("demonstration_costs"):
        out.append(warn("This optimisation was allowed to use DEMONSTRATION costs."))
    return out


def s_schedule(x: Ctx) -> list[dict]:
    out = []
    for c in x.cands:
        rec, _ = reviewed_design(x.db, c)
        plan = x.db.scalar(select(ExecutionPlan).where(ExecutionPlan.design_record_id ==
                                                       rec.id).order_by(
            ExecutionPlan.updated_at.desc()).limit(1)) if rec else None
        if plan is None:
            out.append(gap(f"{x.code(c)}: no execution plan (M28)"))
            continue
        x.cite(f"execution plan {plan.id} revision {plan.revision}")
        r = plan.result
        out.append(kv([("Site", x.code(c)), ("Start", plan.start_date.isoformat()),
                       ("Estimated finish", r.get("finish_date")),
                       ("Duration (calendar days)", r.get("duration_days")),
                       ("Critical path", " → ".join(r.get("critical_path") or [])),
                       ("Plan complete", "yes" if r.get("complete") else
                        "no (inputs missing)")]))
        if x.scope == "site":
            out.append(table(["Task", "Name", "Early start", "Early finish", "Float (days)"],
                             [[t["id"], t.get("name"), t.get("early_start_date") or
                               t.get("early_start"), t.get("early_finish_date") or
                               t.get("early_finish"), t.get("total_float_days")]
                              for t in r.get("tasks", [])][:40]))
    return out


def s_permissions(x: Ctx) -> list[dict]:
    from app.api.v1.endpoints.compliance import build
    out, rows = [], []
    for p in x.projects:
        cands = [c for c in x.cands if c.project_id == p.id]
        if not cands:
            continue
        try:
            res, meta = build(x.db, p.id, cands, None, {})
        except Exception as exc:  # noqa: BLE001
            out.append(gap(f"permission checklist could not be built ({exc})"))
            continue
        x.cite(f"permission registry {meta['version']} ({meta['status']})")
        cases = {(str(k.candidate_site_id), k.rule_id): k for k in x.db.scalars(
            select(PermitCase).where(PermitCase.project_id == p.id,
                                     PermitCase.stage != "withdrawn"))}
        for c in cands:
            for it in res[str(c.id)]["items"]:
                case = cases.get((str(c.id), it["rule_id"])) or cases.get(("None",
                                                                           it["rule_id"]))
                off = (case.decision or {}).get("outcome") if case and \
                    case.stage == "decision_verified" else None
                rows.append([x.code(c), it["rule_id"], it["department"], it["applicability"],
                             case.stage if case else "no case opened",
                             off or "no official decision on record"])
    if rows:
        x.cite("permission cases (M31)")
        out.append(table(["Site", "Requirement", "Department", "Applicability",
                          "Internal stage", "Official status"], rows))
    out.append(para("Internal stages are tracking only. A permission is official only when a "
                    "verified decision order is on record."))
    return out


def s_benefits(x: Ctx) -> list[dict]:
    rows, cap_total, lo, hi, n_rech = [], 0.0, 0.0, 0.0, 0
    for c in x.cands:
        ws = x.latest("water_storage", c)
        if not ws:
            continue
        st = ws.get("storage") or {}
        cap_total += st.get("gross_m3") or 0
        r = (ws.get("estimated_recharge") or {}).get("range_m3")
        if r:
            lo, hi, n_rech = lo + r[0], hi + r[1], n_rech + 1
        rows.append([x.code(c), _n(st.get("gross_m3")), recharge_txt(ws) or "not estimated"])
    out = []
    if rows:
        out.append(table(["Site", "Gross storage (m³)", "Seasonal recharge range (m³)"], rows))
        txt = f"Total modelled storage {_n(cap_total)} m³ in this scope (model estimate)."
        txt += (f" Seasonal recharge {lo:,.0f}–{hi:,.0f} m³ for {n_rech} site(s)."
                if n_rech else " Recharge has not been estimated (no percolation input).")
        out.append(para(txt))
    else:
        out.append(gap("no storage or recharge estimates"))
    hh = x.inputs.get("beneficiaries")
    if hh:
        x.cite(f"entered by the report author ({hh.get('source', 'source not stated')})")
        out.append(para(f"Beneficiaries: {hh.get('text')}"))
    else:
        out.append(gap("beneficiary households/area have not been entered"))
    return out


def s_maintenance(x: Ctx) -> list[dict]:
    from app.execution.service import maintenance
    out = []
    for c in x.cands:
        rec, _ = reviewed_design(x.db, c)
        plan = x.db.scalar(select(ExecutionPlan).where(ExecutionPlan.design_record_id ==
                                                       rec.id).order_by(
            ExecutionPlan.updated_at.desc()).limit(1)) if rec else None
        if plan is None:
            out.append(gap(f"{x.code(c)}: no execution plan, so no maintenance calendar"))
            continue
        m = maintenance(x.db, plan, 5)
        x.cite(f"maintenance calendar of plan {plan.id}")
        out.append(table(["Site", "Date", "Activity"],
                         [[x.code(c), e["date"], e.get("activity") or e["id"]]
                          for e in m.get("events", [])][:20]))
    return out


def s_data_sources(x: Ctx, sections: list[dict]) -> list[dict]:
    ids = [p.id for p in x.projects]
    ds = list(x.db.scalars(select(Dataset).where(Dataset.project_id.in_(ids))))
    demo = [d.name for d in ds if d.is_demo]
    out = [para("Records cited in each section:")]
    out.append(table(["Section", "Records"], [[s["title"], "; ".join(s["sources"]) or "—"]
                                               for s in sections if s["sources"]]))
    lim = ["Values are taken from stored analyses and are only as current as those runs.",
           "Model estimates (runoff, storage, recharge, ranking) are not measurements.",
           "Rule sets marked provisional/unverified have not been confirmed by the "
           "responsible authority.",
           "This report does not certify engineering safety, land title or any approval."]
    if demo:
        lim.insert(0, f"DEMONSTRATION datasets were used: {', '.join(demo)}.")
    gaps = [b["text"] for s in sections for b in s["blocks"] if b["type"] == "gap"]
    out.append({"type": "list", "items": lim})
    if gaps:
        out.append(para(f"{len(gaps)} gaps are marked in this report:"))
        out.append(bullets(gaps[:60]))
    return out


def s_annexures(x: Ctx) -> list[dict]:
    rows = []
    for p in x.projects:
        for d in docs.readable(x.db, p.id, x.role):
            if x.scope == "site" and d.candidate_site_id not in (None, x.cands[0].id):
                continue
            rows.append([d.folder_code or "00", d.title, d.doc_type, d.current_version])
    if not rows:
        return [gap("no documents in the document organizer (M29)")]
    x.cite("document organizer index")
    return [table(["Folder", "Document", "Type", "Version"], sorted(rows)[:80])]


def s_executive(x: Ctx, sections: dict[str, dict]) -> list[dict]:
    n = len(x.cands)
    types = Counter(STRUCT.get(c.structure_type, c.structure_type) for c in x.cands)
    txt = (f"This preliminary report covers {n} candidate site(s) "
           f"({', '.join(f'{v} {k.lower()}' for k, v in sorted(types.items())) or 'none'}) "
           f"for {x.label}.")
    out = [para(txt)]
    gaps = sum(b["type"] == "gap" for s in sections.values() for b in s["blocks"])
    warns = [b["text"] for s in sections.values() for b in s["blocks"]
             if b["type"] == "warning"]
    for key in ("cost", "benefits"):
        for b in sections[key]["blocks"]:
            if b["type"] == "para" and b["text"].startswith(("Sum of", "Total modelled")):
                out.append(para(b["text"]))
    out.append(para(f"{gaps} item(s) are marked 'Not available' and must be completed "
                    "before this report can be relied upon."))
    out += [warn(w) for w in warns[:5]]
    return out


def compile_report(db: Session, store: ObjectStore, project: Project, role: Role, scope: str,
                   cands: list[CandidateSite], inputs: dict, label: str,
                   projects: list[Project]) -> dict[str, Any]:
    x = Ctx(db, store, project, role, scope, cands, inputs, label, projects)
    fns = {"objectives": s_objectives, "location": s_location, "gis": s_gis,
           "hydrology": s_hydrology, "site_selection": s_site_selection,
           "alternatives": s_alternatives, "land": s_land, "environment": s_environment,
           "design": s_design, "model_3d": s_model_3d, "cost": s_cost, "budget": s_budget,
           "schedule": s_schedule, "permissions": s_permissions, "benefits": s_benefits,
           "maintenance": s_maintenance, "annexures": s_annexures}
    built: dict[str, dict] = {}
    for sid, title in SECTIONS:
        if sid in fns:
            x.cur = sid
            built[sid] = {"id": sid, "title": title, "blocks": fns[sid](x)}
    x.cur = "executive_summary"
    built["executive_summary"] = {"id": "executive_summary", "title": SECTIONS[0][1],
                                  "blocks": s_executive(x, built)}
    for s in built.values():
        s["sources"] = sorted(x.sources.get(s["id"], set()))
    x.cur = "data_sources"
    ordered = [built[s] for s, _ in SECTIONS if s in built]
    ds = {"id": "data_sources", "title": "Data sources and limitations",
          "blocks": s_data_sources(x, ordered), "sources": []}
    built["data_sources"] = ds
    sections = [built[s] for s, _ in SECTIONS]
    for i, s in enumerate(sections, start=1):
        s["number"] = i
    return {"title": label, "scope": scope, "project": {"id": str(project.id),
                                                       "code": project.code,
                                                       "name": project.name},
            "candidates": [{"id": str(c.id), "code": x.code(c)} for c in cands],
            "compiled_at": datetime.now(UTC).isoformat(), "sections": sections,
            "gap_count": sum(b["type"] == "gap" for s in sections for b in s["blocks"]),
            "uses_demonstration_data": any(b["type"] == "warning" and "DEMONSTRATION" in
                                           b["text"] for s in sections for b in s["blocks"])
            or any(c.is_demo for c in cands)}


def scope_candidates(db: Session, project: Project, scope: str, candidate_id: uuid.UUID | None,
                     village: str | None, readable_projects: list[Project]
                     ) -> tuple[list[CandidateSite], str, list[Project]]:
    if scope == "site":
        c = db.get(CandidateSite, candidate_id) if candidate_id else None
        if c is None or c.project_id != project.id:
            raise ValueError("candidate_site_id must be a site of this project")
        return [c], f"site {c.candidate_code or c.id} — {project.name}", [project]
    if scope == "village":
        if not village:
            raise ValueError("village is required for a village plan")
        b = db.scalar(select(AdministrativeBoundary).where(
            func.lower(AdministrativeBoundary.level).in_(("village", "revenue_village")),
            func.lower(AdministrativeBoundary.name) == village.lower()).limit(1))
        if b is None:
            raise ValueError(f"No village boundary named '{village}' is loaded; load the "
                             "administrative boundary layer first")
        cs = list(db.scalars(select(CandidateSite).join(
            AdministrativeBoundary, AdministrativeBoundary.id == b.id).where(
            CandidateSite.project_id == project.id,
            func.ST_Contains(AdministrativeBoundary.geom, CandidateSite.geom))
            .order_by(CandidateSite.candidate_code)))
        return cs, f"village plan — {b.name}" + (" (demonstration boundary)" if b.is_demo
                                                 else ""), [project]
    if scope == "district":
        if not project.district:
            raise ValueError("The project has no district recorded")
        projs = [p for p in readable_projects if p.district == project.district]
        cs = list(db.scalars(select(CandidateSite).where(
            CandidateSite.project_id.in_([p.id for p in projs]))
            .order_by(CandidateSite.candidate_code)))
        return cs, f"district conservation master plan — {project.district}", projs
    raise ValueError("scope must be site, village or district")


def oversight(role: Role) -> bool:
    return role in OVERSIGHT_ROLES
