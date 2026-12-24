"""M22 hydrological scenario comparison and specialist hydraulic result imports."""

import csv
import io
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from shapely.geometry import mapping
from sqlalchemy import select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.geo.geometry import parse_geometry
from app.ingest.storage import ObjectStore
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.models.scenarios import HydraulicImport
from app.processing.jobs import params_hash, software_versions
from app.scenarios import charts
from app.scenarios import service as svc
from app.services import audit

router = APIRouter(prefix="/projects/{project_id}", tags=["hydrological scenarios"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]
Reviewer = Annotated[ProjectContext, Depends(require_project(Permission.DESIGN_REVIEW))]


class Future(BaseModel):
    rainfall_change_pct: float = Field(ge=-80, le=200)
    runoff_elasticity: float = Field(default=1.0, gt=0, le=5,
                                     description="% runoff change per % rainfall change "
                                                 "(sensitivity parameter)")


class Evaporation(BaseModel):
    monthly: dict[int, float]
    source: str = Field(min_length=3)


class RunIn(BaseModel):
    water_storage_result_id: uuid.UUID
    runoff_result_id: uuid.UUID
    candidate_ids: list[str] | None = None
    future: list[Future] = Field(default_factory=list, max_length=6)
    evaporation_mm_day: Evaporation | None = None


@router.post("/scenarios/run")
def run(body: RunIn, request: Request, ctx: Siter, db: DB, settings: Config):
    p = body.model_dump(mode="json", exclude_none=True)
    out = svc.run(db, ObjectStore(settings.storage_dir), ctx.project, p)
    out["map"] = svc.catchment_layer(out, db)
    row = AnalysisResult(project_id=ctx.project.id, kind="hydro_scenarios", params=p,
                         params_hash=params_hash("hydro_scenarios", p, []),
                         inputs=[{"water_storage_result_id": p["water_storage_result_id"]},
                                 {"runoff_result_id": p["runoff_result_id"]}],
                         result=out, software=software_versions(),
                         created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "scenarios.run", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"scenarios": list(out["scenarios"])})
    db.commit()
    return {"id": str(row.id), **_summary(out)}


def _summary(out: dict) -> dict:
    """Result without daily series and map geometry (fetch those separately)."""
    sc = {k: {kk: vv for kk, vv in v.items() if kk != "series"}
          for k, v in out["scenarios"].items()}
    return {**{k: v for k, v in out.items() if k not in ("scenarios", "map")}, "scenarios": sc}


def _get(db, ctx, rid) -> AnalysisResult:
    r = db.get(AnalysisResult, rid)
    if r is None or r.project_id != ctx.project.id or r.kind != "hydro_scenarios":
        raise NotFoundError("Scenario run not found")
    return r


@router.get("/scenarios/{run_id}")
def get_run(run_id: uuid.UUID, ctx: Reader, db: DB, include_series: bool = False):
    r = _get(db, ctx, run_id)
    body = {k: v for k, v in r.result.items() if k != "map"} if include_series \
        else _summary(r.result)
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), **body}


@router.get("/scenarios/{run_id}/map.geojson")
def run_map(run_id: uuid.UUID, ctx: Reader, db: DB):
    return _get(db, ctx, run_id).result["map"]


@router.get("/scenarios/{run_id}/compare")
def compare(run_id: uuid.UUID, ctx: Reader, db: DB):
    """Scenario × structure table, before vs after downstream availability."""
    out = _get(db, ctx, run_id).result
    rows = []
    for name, sc in out["scenarios"].items():
        b, a = sc["network_outflow_m3"]["before"], sc["network_outflow_m3"]["after"]
        rows.append({"scenario": name, "kind": sc["kind"], "runoff_mm": sc["runoff_mm"],
                     "outflow_before_m3": b, "outflow_after_m3": a,
                     "retained_m3": round(sum(s["retained_m3"]
                                              for s in sc["structures"].values()), 1),
                     "recharge_m3": round(sum(s["recharge_m3"]
                                              for s in sc["structures"].values()), 1),
                     "evaporation_m3": round(sum(s["evaporation_m3"]
                                                 for s in sc["structures"].values()), 1),
                     "downstream_reduction_pct": round(100 * (1 - a / b), 1) if b else None,
                     "structures_spilling": sum(1 for s in sc["structures"].values()
                                                if s["spill_days"]),
                     "mass_balance_error_m3": sc["mass_balance"]["error_m3"],
                     "warnings": sc["warnings"]})
    return {"rows": rows, "notice": out["notice"],
            "specialist_results": out["specialist_results"]}


@router.get("/scenarios/{run_id}/charts/storage.svg")
def storage_chart(run_id: uuid.UUID, ctx: Reader, db: DB, scenario: str):
    out = _get(db, ctx, run_id).result
    sc = out["scenarios"].get(scenario)
    if sc is None:
        raise NotFoundError("Scenario not in this run", details={"available":
                                                                  list(out["scenarios"])})
    panels = [(f"{out['network'][k]['code']} ({out['network'][k]['structure_type']})",
               sc["series"][k], out["network"][k]["gross_m3"])
              for k in out["order_upstream_to_downstream"]]
    svg = charts.storage_small_multiples(f"Daily storage, {scenario} scenario "
                                         f"({out['season']})", panels)
    return Response(svg, media_type="image/svg+xml")


@router.get("/scenarios/{run_id}/charts/availability.svg")
def availability_chart(run_id: uuid.UUID, ctx: Reader, db: DB):
    out = _get(db, ctx, run_id).result
    groups = [(n, sc["network_outflow_m3"]["before"], sc["network_outflow_m3"]["after"])
              for n, sc in out["scenarios"].items()]
    svg = charts.availability_bars("Water leaving the network: before vs after works", groups)
    return Response(svg, media_type="image/svg+xml")


# ---- specialist hydraulic results ------------------------------------------------------


class ImportIn(BaseModel):
    software: str = Field(min_length=2, max_length=120)
    software_version: str | None = None
    modeller: str = Field(min_length=2, max_length=200,
                          description="Organisation or specialist who ran the model")
    scenario_name: str = Field(min_length=2, max_length=200)
    result_type: Literal["flood_extent", "water_level_timeseries", "discharge_timeseries",
                         "peak_values"]
    validation_statement: str = Field(min_length=10, description="What the modeller states "
                                      "about calibration/validation; recorded as given")
    candidate_site_id: uuid.UUID | None = None
    extent_geojson: dict | None = None
    timeseries: list[dict[str, Any]] | None = None
    timeseries_csv: str | None = Field(default=None, description="CSV with columns time,value")
    unit: str | None = None
    peak_values: dict[str, float] | None = None


@router.post("/hydraulic-imports", status_code=status.HTTP_201_CREATED)
def import_result(body: ImportIn, request: Request, ctx: Siter, db: DB):
    data: dict[str, Any] = {"unit": body.unit}
    if body.candidate_site_id:
        c = db.get(CandidateSite, body.candidate_site_id)
        if c is None or c.project_id != ctx.project.id:
            raise NotFoundError("Candidate not found in this project")
    if body.result_type == "flood_extent":
        g = parse_geometry(body.extent_geojson, expected="MULTIPOLYGON")
        data["extent_geojson"] = mapping(g)
    elif body.result_type.endswith("timeseries"):
        rows = body.timeseries
        if rows is None and body.timeseries_csv:
            rows = list(csv.DictReader(io.StringIO(body.timeseries_csv)))
        try:
            ts = [{"time": str(r["time"]), "value": float(r["value"])} for r in rows or []]
        except (KeyError, TypeError, ValueError) as e:
            raise ValidationAppError("Timeseries rows need time and numeric value") from e
        if len(ts) < 2 or not body.unit:
            raise ValidationAppError("A timeseries needs at least 2 rows and a unit")
        data["timeseries"] = ts
        data["peak"] = max(r["value"] for r in ts)
    else:
        if not body.peak_values or not body.unit:
            raise ValidationAppError("peak_values and unit are required")
        data["peak_values"] = body.peak_values
    h = HydraulicImport(project_id=ctx.project.id, candidate_site_id=body.candidate_site_id,
                        software=body.software, software_version=body.software_version,
                        modeller=body.modeller, scenario_name=body.scenario_name,
                        result_type=body.result_type,
                        validation_statement=body.validation_statement, data=data,
                        imported_by_id=ctx.auth.user.id)
    db.add(h)
    db.flush()
    audit.record(db, "hydraulic.import", actor=ctx.auth.user, request=request,
                 entity_type="hydraulic_import", entity_id=h.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"software": h.software, "type": h.result_type})
    db.commit()
    return _imp(h)


def _imp(h: HydraulicImport) -> dict:
    return {"id": str(h.id), "software": h.software, "software_version": h.software_version,
            "modeller": h.modeller, "scenario_name": h.scenario_name,
            "result_type": h.result_type, "validation_statement": h.validation_statement,
            "status": h.status, "data": h.data,
            "candidate_site_id": str(h.candidate_site_id) if h.candidate_site_id else None,
            "imported_at": h.imported_at.isoformat(), "review_notes": h.review_notes,
            "label": "SPECIALIST RESULT (external; not produced or validated by JALNIVA)"}


@router.get("/hydraulic-imports")
def list_imports(ctx: Reader, db: DB):
    return [_imp(h) for h in db.scalars(select(HydraulicImport).where(
        HydraulicImport.project_id == ctx.project.id).order_by(HydraulicImport.imported_at))]


class ImportReview(BaseModel):
    decision: Literal["reviewed", "rejected"]
    notes: str = Field(min_length=5)


@router.post("/hydraulic-imports/{import_id}/review")
def review_import(import_id: uuid.UUID, body: ImportReview, request: Request, ctx: Reviewer,
                  db: DB):
    h = db.get(HydraulicImport, import_id)
    if h is None or h.project_id != ctx.project.id:
        raise NotFoundError("Import not found")
    if h.imported_by_id == ctx.auth.user.id:
        raise ForbiddenError("An import must be reviewed by someone other than the importer")
    h.status, h.review_notes = body.decision, body.notes
    h.reviewed_by_id, h.reviewed_at = ctx.auth.user.id, datetime.now(UTC)
    audit.record(db, "hydraulic.review", actor=ctx.auth.user, request=request,
                 entity_type="hydraulic_import", entity_id=h.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details={"decision": h.status})
    db.commit()
    out = _imp(h)
    out["review_meaning"] = ("Checked for completeness and applicability by a JALNIVA "
                             "reviewer; the model's correctness remains the modeller's.")
    return out
