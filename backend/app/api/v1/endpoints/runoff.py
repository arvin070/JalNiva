"""M09 rainfall and runoff APIs."""

import csv
import hashlib
import json
import tempfile
import uuid
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from geoalchemy2.shape import from_shape
from pydantic import BaseModel, Field, model_validator
from shapely.geometry import Point
from sqlalchemy import delete, func, select

from app.api.deps import DB, Auth, Config, ProjectContext, require_project
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.hydro import rainfall as rf
from app.hydro import scs
from app.ingest.storage import ObjectStore
from app.models.hydro import AnalysisResult, RainfallObservation
from app.processing import vector_ops
from app.processing.jobs import software_versions
from app.services import audit
from app.services import runoff as svc
from app.services.processing_io import input_version

# Stored result kinds. Seasonal runs are "runoff_seasonal", the name M21, M22 and M32 read
# (before 2026-12-24 they were stored as "runoff_season"; readers accept both).
RESULT_KIND = {"event": "runoff_event", "season": "runoff_seasonal"}
SEASONAL_KINDS = ("runoff_seasonal", "runoff_season")

router = APIRouter(prefix="/projects/{project_id}", tags=["rainfall and runoff"])
ref_router = APIRouter(tags=["rainfall and runoff"])

Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Importer = Annotated[ProjectContext, Depends(require_project(Permission.DATASET_IMPORT))]
Analyst = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]

DEFAULT_PCT = {"dry": 20.0, "normal": 50.0, "heavy": 80.0}


# ---- rainfall --------------------------------------------------------------------------


class RainImportIn(BaseModel):
    dataset_version_id: uuid.UUID
    station_column: str | None = None
    csv_mapping: dict[str, str] | None = None
    from_unit: str | None = None


@router.post("/rainfall/import")
def import_rainfall(body: RainImportIn, request: Request, ctx: Importer, db: DB,
                    settings: Config):
    """Load a rainfall CSV version into daily observations (replacing an earlier import
    of the same version). Values are normalised to mm; duplicates and negatives removed."""
    v = input_version(db, ctx.project, body.dataset_version_id, kinds=("rainfall",),
                      formats=("csv",))
    store = ObjectStore(settings.storage_dir)
    meta = v.metadata_ or {}
    mapping = {**(meta.get("mapping") or {}), **(body.csv_mapping or {})}
    if "station" in (meta.get("columns") or []) and not body.station_column:
        body.station_column = "station"
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "r.csv"
        report = vector_ops.process_table(
            store.resolve(v.storage_uri), out, mapping=mapping, kind="rainfall", aoi_4326=None,
            from_unit=body.from_unit or (v.units or "mm"), to_unit="mm", dedupe=True,
            station_col=body.station_column)
        rows = list(csv.DictReader(open(out)))
    db.execute(delete(RainfallObservation).where(
        RainfallObservation.dataset_version_id == v.id))
    for r in rows:
        geom = from_shape(Point(float(r["lon"]), float(r["lat"])), srid=4326) \
            if r["lon"] and r["lat"] else None
        db.add(RainfallObservation(project_id=ctx.project.id, dataset_version_id=v.id,
                                   station_id=r["station"], obs_date=date.fromisoformat(r["date"]),
                                   rainfall_mm=float(r["rainfall_mm"]), geom=geom))
    audit.record(db, "rainfall.import", actor=ctx.auth.user, request=request,
                 entity_type="dataset_version", entity_id=v.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details={"rows": len(rows)})
    db.commit()
    return {"imported": len(rows), "stations": sorted(report["series"]),
            "rejected": report["input_rows_rejected"],
            "duplicates_removed": report.get("duplicates_removed", 0),
            "series": report["series"], "is_demo": v.dataset.is_demo}


@router.get("/rainfall/stations")
def stations(ctx: Reader, db: DB):
    rows = db.execute(select(
        RainfallObservation.station_id, RainfallObservation.dataset_version_id,
        func.min(RainfallObservation.obs_date), func.max(RainfallObservation.obs_date),
        func.count()).where(RainfallObservation.project_id == ctx.project.id)
        .group_by(RainfallObservation.station_id, RainfallObservation.dataset_version_id))
    return [{"station_id": s, "dataset_version_id": str(v), "first": a.isoformat(),
             "last": b.isoformat(), "days": n,
             "completeness": round(n / ((b - a).days + 1), 4)} for s, v, a, b, n in rows]


def _stats(db, ctx, station_id, dataset_version_id, min_completeness):
    sid, series = svc.station_series(db, ctx.project, station_id, dataset_version_id)
    return sid, series, rf.analyse(series, min_completeness)


@router.get("/rainfall/stats")
def rainfall_stats(ctx: Reader, db: DB, station_id: str | None = None,
                   dataset_version_id: uuid.UUID | None = None,
                   min_completeness: Annotated[float, Query(gt=0, le=1)] = 0.9):
    sid, _, stats = _stats(db, ctx, station_id, dataset_version_id, min_completeness)
    stats["station_id"] = sid
    stats["charts"] = {
        "monthly_mean_mm": [{"month": m, "mm": v} for m, v in stats["monthly_mean_mm"].items()],
        "annual_total_mm": [{"year": r["year"], "mm": r.get("total_mm"),
                             "complete": r["complete"]} for r in stats["years"]],
        "seasonal_total_mm": [{"year": r["year"], **r["seasons_mm"]} for r in stats["years"]],
    }
    return stats


@router.get("/rainfall/scenarios")
def rainfall_scenarios(ctx: Reader, db: DB, station_id: str | None = None,
                       dataset_version_id: uuid.UUID | None = None,
                       dry_pct: float = 20, normal_pct: float = 50, heavy_pct: float = 80,
                       min_completeness: Annotated[float, Query(gt=0, le=1)] = 0.9):
    sid, _, stats = _stats(db, ctx, station_id, dataset_version_id, min_completeness)
    pct = {"dry": dry_pct, "normal": normal_pct, "heavy": heavy_pct}
    return {"station_id": sid, **rf.scenarios(stats, pct), "extremes": stats["extremes"]}


# ---- curve numbers ----------------------------------------------------------------------


@ref_router.get("/runoff/cn-table")
def cn_table(auth: Auth):
    return {"source": scs.SOURCE, "hydrologic_soil_groups": list(scs.HSG),
            "land_uses": {k: {"description": d, **dict(zip(scs.HSG, v, strict=True))}
                          for k, (d, v) in scs.TR55.items()},
            "not_in_tr55": list(scs.NOT_IN_TR55),
            "note": "Land uses not listed need a caller-supplied CN with a cited source."}


# ---- estimation --------------------------------------------------------------------------


class RainSpec(BaseModel):
    mode: Literal["event", "season"]
    depth_mm: float | None = Field(default=None, gt=0, le=2000)
    scenario: Literal["dry", "normal", "heavy"] | None = None
    return_period: int | None = Field(default=None, ge=2, le=100)
    season: Literal["winter", "pre_monsoon", "sw_monsoon", "ne_monsoon", "annual"] | None = None
    station_id: str | None = None
    dataset_version_id: uuid.UUID | None = None
    percentiles: dict[str, float] = Field(default_factory=lambda: dict(DEFAULT_PCT))
    min_completeness: float = Field(default=0.9, gt=0, le=1)

    @model_validator(mode="after")
    def _check(self) -> "RainSpec":
        if self.mode == "event" and sum(x is not None for x in
                                        (self.depth_mm, self.scenario, self.return_period)) != 1:
            raise ValueError("event mode needs exactly one of depth_mm, scenario, return_period")
        if self.mode == "season" and self.season is None:
            raise ValueError("season mode needs season")
        return self


class CNSpec(BaseModel):
    composition: list[dict[str, Any]] | None = None
    layers: dict[str, Any] | None = None
    overrides: dict[str, dict[str, Any]] | None = None

    @model_validator(mode="after")
    def _one(self) -> "CNSpec":
        if (self.composition is None) == (self.layers is None):
            raise ValueError("give exactly one of composition or layers")
        return self


class EstimateIn(BaseModel):
    watershed_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    rainfall: RainSpec
    cn: CNSpec
    lam: Literal[0.2, 0.05] = Field(default=0.2, alias="lambda")
    amc: Literal["I", "II", "III", "auto"] = "II"
    amc_season: Literal["growing", "dormant"] = "growing"
    sensitivity: bool = True

    model_config = {"populate_by_name": True}


def _event_depth(spec: RainSpec, db, ctx) -> tuple[float, dict[str, Any]]:
    if spec.depth_mm is not None:
        return spec.depth_mm, {"source": "user-specified storm depth"}
    sid, _, stats = _stats(db, ctx, spec.station_id, spec.dataset_version_id,
                           spec.min_completeness)
    if spec.scenario:
        sc = rf.scenarios(stats, spec.percentiles)
        depth = sc["event_1day_mm"][spec.scenario]
        if depth is None:
            raise ValidationAppError("Not enough complete years for event scenarios")
        q = spec.percentiles[spec.scenario]
        return depth, {"source": f"{spec.scenario} 1-day storm: P{q:g} of annual maximum "
                                 "daily rainfall", "station_id": sid,
                       "years_used": sc["years_used"], "caution": sc.get("caution")}
    g = stats["extremes"]
    if not g.get("available"):
        raise ValidationAppError(g.get("reason", "Frequency analysis unavailable"))
    lvl = next((r for r in g["return_levels"] if r["return_period_years"] == spec.return_period),
               None)
    if lvl is None:
        raise ValidationAppError("return_period must be 2, 5, 10, 25, 50 or 100")
    return lvl["depth_mm"], {"source": f"{spec.return_period}-year 1-day storm (Gumbel)",
                             "station_id": sid, "interval_mm": lvl["approx_95pct_interval_mm"]}


@router.post("/runoff/estimate")
def estimate(body: EstimateIn, request: Request, ctx: Analyst, db: DB, settings: Config):
    store = ObjectStore(settings.storage_dir)
    u = svc.resolve_units(db, ctx.project, body.watershed_ids)
    overrides = body.cn.overrides

    comps_by_unit, comp_meta = {}, {}
    for uid, w in u["units"].items():
        if body.cn.composition is not None:
            comps_by_unit[uid] = scs.components(body.cn.composition, overrides)
            comp_meta[uid] = {"method": "user composition"}
        else:
            comp, meta = svc.composition_from_layers(db, store, ctx.project, svc.unit_geom(w),
                                                     body.cn.layers)
            comps_by_unit[uid] = scs.components(comp, overrides)
            comp_meta[uid] = meta
    warnings = []
    for uid, m in comp_meta.items():
        if m.get("coverage") is not None and m["coverage"] < 0.9:
            warnings.append(f"Land use/soil layers cover only {m['coverage']:.0%} of unit "
                            f"{u['units'][uid].code or uid}; fractions were renormalised")
    if any(c.land_use in scs.NOT_IN_TR55 for cs in comps_by_unit.values() for c in cs):
        warnings.append("Some curve numbers come from caller overrides, not TR-55")
    if any(w.is_demo for w in u["units"].values()):
        warnings.append("DEMONSTRATION DATA: watershed geometry is synthetic")

    spec = body.rainfall
    unit_area = {uid: svc.unit_area_m2(w) for uid, w in u["units"].items()}
    result: dict[str, Any] = {"mode": spec.mode, "lambda": body.lam, "disclaimer": svc.DISCLAIMER}

    if spec.mode == "event":
        amc = "II" if body.amc == "auto" else body.amc
        depth, rain_meta = _event_depth(spec, db, ctx)
        per_unit = {uid: scs.event(depth, comps_by_unit[uid], lam=body.lam, amc=amc)
                    for uid in u["units"]}
        ranges = {uid: svc._range_event(depth, comps_by_unit[uid], body.lam, amc)
                  for uid in u["units"]}

        def summarise(unit_ids):
            area = sum(unit_area[x] for x in unit_ids)
            q = sum(per_unit[x]["runoff_mm"] * unit_area[x] for x in unit_ids) / area
            lo = sum(ranges[x]["low_mm"] * unit_area[x] for x in unit_ids) / area
            hi = sum(ranges[x]["high_mm"] * unit_area[x] for x in unit_ids) / area
            return {"area_km2": round(area / 1e6, 4), "rainfall_mm": depth,
                    "rainfall_volume_m3": svc.volumes(depth, area),
                    "runoff_mm": round(q, 2), "runoff_volume_m3": svc.volumes(q, area),
                    "runoff_coefficient": round(q / depth, 4),
                    "uncertainty": {"runoff_mm": [round(lo, 2), round(hi, 2)],
                                    "runoff_volume_m3": [svc.volumes(lo, area),
                                                         svc.volumes(hi, area)],
                                    "basis": "AMC I–III × λ ∈ {0.05, 0.2}"}}
        result.update(rainfall=rain_meta | {"depth_mm": depth}, amc=amc,
                      kind="event runoff (single storm)")
        unit_rows = {uid: {**per_unit[uid], "area_km2": round(unit_area[uid] / 1e6, 4),
                           "composition_source": comp_meta[uid]} for uid in u["units"]}
        if body.sensitivity:
            first = next(iter(u["units"]))
            result["sensitivity"] = svc.sensitivity_event(depth, comps_by_unit[first],
                                                          body.lam, amc)
    else:
        sid, series, stats = _stats(db, ctx, spec.station_id, spec.dataset_version_id,
                                    spec.min_completeness)
        by_day = dict(series)
        months = tuple(range(1, 13)) if spec.season == "annual" else rf.SEASONS[spec.season]
        years = [r["year"] for r in stats["years"]
                 if (r["complete"] if spec.season == "annual"
                     else r["seasons_mm"].get(spec.season) is not None)]
        if not years:
            raise ValidationAppError(f"No complete {spec.season} records at this station")
        amc = body.amc
        unit_year: dict[Any, dict[int, dict]] = defaultdict(dict)
        for y in years:
            days = sorted((d, v) for d, v in by_day.items()
                          if d.year == y and d.month in months)
            for uid in u["units"]:
                unit_year[uid][y] = scs.daily_series(days, comps_by_unit[uid], lam=body.lam,
                                                     amc=amc, amc_season=body.amc_season)

        def summarise(unit_ids):
            area = sum(unit_area[x] for x in unit_ids)
            yearly = []
            for y in years:
                p = unit_year[unit_ids[0]][y]["rainfall_mm"]
                q = sum(unit_year[x][y]["runoff_mm"] * unit_area[x] for x in unit_ids) / area
                yearly.append({"year": y, "rainfall_mm": p, "runoff_mm": round(q, 2),
                               "runoff_volume_m3": svc.volumes(q, area)})
            qs = [r["runoff_mm"] for r in yearly]
            pct = {k: round(rf.percentile(qs, v), 2) for k, v in spec.percentiles.items()}
            dep = rf.percentile(qs, 25)
            return {"area_km2": round(area / 1e6, 4), "years": yearly,
                    "runoff_mm": {"median": round(rf.percentile(qs, 50), 2), **pct,
                                  "dependable_75pct": round(dep, 2)},
                    "runoff_volume_m3": {"median": svc.volumes(rf.percentile(qs, 50), area),
                                         **{k: svc.volumes(v, area) for k, v in pct.items()},
                                         "dependable_75pct": svc.volumes(dep, area)},
                    "rainfall_mm_median": round(rf.percentile([r["rainfall_mm"] for r in yearly],
                                                              50), 1)}
        result.update(rainfall={"station_id": sid, "season": spec.season,
                                "years": years, "source": "daily observations"},
                      amc=amc, kind="long-term seasonal water availability",
                      assumptions=["Each rainy day is treated as one SCS-CN event.",
                                   "Missing days in a ≥90%-complete season add no runoff.",
                                   "75% dependable = runoff equalled or exceeded in 75% of "
                                   "years (25th percentile).",
                                   "Gross runoff before evaporation, abstraction and losses."])
        unit_rows = {uid: {"area_km2": round(unit_area[uid] / 1e6, 4),
                           "years": {y: unit_year[uid][y] for y in years},
                           "composition_source": comp_meta[uid]} for uid in u["units"]}
        if len(years) < 10:
            warnings.append(f"Only {len(years)} seasons of record; long-term statistics "
                            "are uncertain")

    result["watersheds"] = [{"id": str(w.id), "name": w.name, "code": w.code,
                             "level": w.level, **summarise(u["covers"][w.id]),
                             "units_counted": len(u["covers"][w.id])}
                            for w in u["selected"]]
    all_units = list(u["units"])
    result["aggregate"] = {**summarise(all_units), "units_counted": len(all_units),
                           "nested_selections": u["nested"],
                           "method": "each incremental unit counted once"}
    result["units"] = [{"id": str(k), "code": u["units"][k].code, **v}
                       for k, v in unit_rows.items()]
    result["warnings"] = warnings
    if spec.mode == "event":
        result["charts"] = {
            "runoff_by_component": result["units"][0]["components"],
            "sensitivity_tornado": result.get("sensitivity", [])}
    else:
        result["charts"] = {"seasonal_runoff_by_year": result["aggregate"]["years"]}

    params = body.model_dump(mode="json", by_alias=True)
    row = AnalysisResult(
        project_id=ctx.project.id, kind=RESULT_KIND[spec.mode], params=params,
        params_hash=hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest(),
        inputs=[{"watershed_id": str(x)} for x in all_units], result=result,
        software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "runoff.estimate", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"mode": spec.mode, "watersheds": [str(x) for x in body.watershed_ids]})
    db.commit()
    return {"id": str(row.id), **result}


@router.get("/runoff/results")
def results(ctx: Reader, db: DB):
    rows = db.scalars(select(AnalysisResult).where(
        AnalysisResult.project_id == ctx.project.id,
        AnalysisResult.kind.like("runoff_%")).order_by(AnalysisResult.created_at.desc()))
    return [{"id": str(r.id), "kind": r.kind, "created_at": r.created_at.isoformat(),
             "params": r.params,
             "aggregate": r.result.get("aggregate", {}).get("runoff_volume_m3")} for r in rows]


@router.get("/runoff/results/{result_id}")
def result_detail(result_id: uuid.UUID, ctx: Reader, db: DB):
    r = db.get(AnalysisResult, result_id)
    if r is None or r.project_id != ctx.project.id:
        raise NotFoundError("Result not found")
    return {"id": str(r.id), "kind": r.kind, "params": r.params, "params_hash": r.params_hash,
            "software": r.software, "created_at": r.created_at.isoformat(), **r.result}

