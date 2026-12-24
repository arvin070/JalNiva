"""M10 soil and groundwater APIs: observation imports, well seasons, analysis layers."""

import csv
import uuid
from collections import defaultdict
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from geoalchemy2.shape import from_shape, to_shape
from pydantic import BaseModel, Field
from shapely.geometry import Point
from sqlalchemy import delete, select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.processing import job_out, start_job
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.hydro import groundwater as gw
from app.ingest.inspect import _parse_date
from app.ingest.storage import ObjectStore
from app.models.hydro import AnalysisResult
from app.models.processing import ProcessingJob
from app.models.subsurface import GroundwaterObservation, InfiltrationObservation
from app.processing.groundwater_job import DISCLAIMER, GEOLOGY_SCORES
from app.processing.raster_ops import unit_factor
from app.services import audit
from app.services.processing_io import input_version, version_ref

router = APIRouter(prefix="/projects/{project_id}", tags=["soil and groundwater"])

Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Importer = Annotated[ProjectContext, Depends(require_project(Permission.DATASET_IMPORT))]
Writer = Annotated[ProjectContext, Depends(require_project(Permission.GEODATA_WRITE))]


class ObsImportIn(BaseModel):
    dataset_version_id: uuid.UUID
    id_column: str | None = Field(default=None, description="well or test-site id column")
    csv_mapping: dict[str, str] | None = None
    method_column: str | None = None
    from_unit: str | None = None


def _read_points(store, v, body: ObsImportIn, value_unit: str, need_date: bool
                 ) -> tuple[list[dict], dict[str, int]]:
    meta = v.metadata_ or {}
    m = {**(meta.get("mapping") or {}), **(body.csv_mapping or {})}
    if not (m.get("lon") and m.get("lat") and m.get("value")):
        raise ValidationAppError("Observations need lon, lat and value columns (csv_mapping)",
                                 details={"columns": meta.get("columns")})
    factor = unit_factor((body.from_unit or v.units or value_unit), value_unit)
    rows, bad = [], defaultdict(int)
    with open(store.resolve(v.storage_uri), encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            try:
                lon, lat = float(r[m["lon"]]), float(r[m["lat"]])
                val = float(r[m["value"]]) * factor
            except (TypeError, ValueError, KeyError):
                bad["non_numeric"] += 1
                continue
            d = _parse_date(r.get(m.get("date") or "", "") or "")
            if need_date and d is None:
                bad["bad_date"] += 1
                continue
            if val < 0:
                bad["negative_value"] += 1
                continue
            rows.append({"id": (r.get(body.id_column) if body.id_column else None)
                         or f"{lon:.5f},{lat:.5f}", "lon": lon, "lat": lat, "date": d,
                         "value": val, "method": r.get(body.method_column)
                         if body.method_column else None})
    return rows, dict(bad)


@router.post("/groundwater/import")
def import_groundwater(body: ObsImportIn, request: Request, ctx: Importer, db: DB,
                       settings: Config):
    v = input_version(db, ctx.project, body.dataset_version_id, kinds=("groundwater",),
                      formats=("csv",))
    rows, bad = _read_points(ObjectStore(settings.storage_dir), v, body, "m", True)
    db.execute(delete(GroundwaterObservation).where(
        GroundwaterObservation.dataset_version_id == v.id))
    seen = set()
    dup = 0
    for r in rows:
        key = (r["id"], r["date"])
        if key in seen:
            dup += 1
            continue
        seen.add(key)
        db.add(GroundwaterObservation(project_id=ctx.project.id, dataset_version_id=v.id,
                                      well_id=r["id"], obs_date=r["date"],
                                      depth_mbgl=round(r["value"], 3),
                                      geom=from_shape(Point(r["lon"], r["lat"]), srid=4326)))
    audit.record(db, "groundwater.import", actor=ctx.auth.user, request=request,
                 entity_type="dataset_version", entity_id=v.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details={"rows": len(seen)})
    db.commit()
    return {"imported": len(seen), "wells": len({r["id"] for r in rows}), "rejected": bad,
            "duplicates_removed": dup, "units": "m below ground level"}


@router.post("/infiltration/import")
def import_infiltration(body: ObsImportIn, request: Request, ctx: Importer, db: DB,
                        settings: Config):
    v = input_version(db, ctx.project, body.dataset_version_id, kinds=("infiltration",),
                      formats=("csv",))
    rows, bad = _read_points(ObjectStore(settings.storage_dir), v, body, "mm", False)
    db.execute(delete(InfiltrationObservation).where(
        InfiltrationObservation.dataset_version_id == v.id))
    for r in rows:
        db.add(InfiltrationObservation(project_id=ctx.project.id, dataset_version_id=v.id,
                                       site_id=r["id"], obs_date=r["date"],
                                       rate_mm_h=round(r["value"], 3), method=r["method"],
                                       geom=from_shape(Point(r["lon"], r["lat"]), srid=4326)))
    db.commit()
    return {"imported": len(rows), "rejected": bad, "units": "mm/h"}


@router.get("/groundwater/wells")
def wells(ctx: Reader, db: DB, pre_months: Annotated[list[int], Query()] = [4, 5],  # noqa: B006
          post_months: Annotated[list[int], Query()] = [11, 12]):  # noqa: B006
    """Seasonal depth per well: pre/post-monsoon means, fluctuation, trend, gaps."""
    by: dict[str, list] = defaultdict(list)
    loc: dict[str, Any] = {}
    for o in db.scalars(select(GroundwaterObservation).where(
            GroundwaterObservation.project_id == ctx.project.id)
            .order_by(GroundwaterObservation.obs_date)):
        by[o.well_id].append((o.obs_date, o.depth_mbgl))
        loc[o.well_id] = to_shape(o.geom).__geo_interface__
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": loc[w],
         "properties": {"well_id": w, **gw.well_seasons(recs, tuple(pre_months),
                                                        tuple(post_months))}}
        for w, recs in by.items()],
        "note": "Depth below ground level in metres; fluctuation = pre − post (positive = "
                "the water table rose after the monsoon)."}


class LayerSpecIn(BaseModel):
    version_id: uuid.UUID
    hsg_field: str | None = None
    texture_field: str | None = None
    permeability_field: str | None = None


class GeologyIn(BaseModel):
    version_id: uuid.UUID
    field: str
    class_map: dict[str, Literal["high", "moderate", "low", "very_low"]]
    source: str = Field(min_length=3, description="Basis of the permeability classes")


class GroundwaterIn(BaseModel):
    dataset_version_id: uuid.UUID | None = None
    season: Literal["pre_monsoon", "post_monsoon"] = "pre_monsoon"
    pre_months: list[int] = [4, 5]
    post_months: list[int] = [11, 12]
    min_wells: int = Field(default=6, ge=3, le=1000)
    max_distance_m: float = Field(default=5000, gt=0)
    power: float = Field(default=2.0, gt=0, le=6)


class InfiltrationIn(BaseModel):
    min_points: int = Field(default=6, ge=3)
    max_distance_m: float = Field(default=3000, gt=0)


class SoilGroundwaterIn(BaseModel):
    dem_version_id: uuid.UUID
    aoi: dict[str, Any] | None = None
    soil: LayerSpecIn | None = None
    geology: GeologyIn | None = None
    groundwater: GroundwaterIn = GroundwaterIn()
    infiltration: InfiltrationIn = InfiltrationIn()
    drainage_job_id: uuid.UUID | None = None
    weights: dict[str, dict[str, float]] = Field(default_factory=dict)
    slope_zero_pct: float = Field(default=20.0, gt=0)


@router.post("/soil-groundwater", status_code=status.HTTP_202_ACCEPTED)
def run(body: SoilGroundwaterIn, request: Request, ctx: Writer, db: DB, settings: Config):
    v = input_version(db, ctx.project, body.dem_version_id, kinds=("dem",), formats=("geotiff",))
    inputs = [version_ref(v)]
    for spec, kind in ((body.soil, "soil"), (body.geology, "geology")):
        if spec is not None:
            inputs.append(version_ref(input_version(db, ctx.project, spec.version_id,
                                                    kinds=(kind,))))
    if body.drainage_job_id:
        dj = db.get(ProcessingJob, body.drainage_job_id)
        if dj is None or dj.project_id != ctx.project.id or dj.job_type != "drainage":
            raise ValidationAppError("drainage_job_id must be a drainage job of this project")
    return job_out(start_job(db, settings, ctx, request, job_type="soil_groundwater",
                             params=body.model_dump(mode="json", exclude_none=True),
                             inputs=inputs))


@router.get("/soil-groundwater/{job_id}")
def summary(job_id: uuid.UUID, ctx: Reader, db: DB):
    r = db.scalar(select(AnalysisResult).where(AnalysisResult.job_id == job_id,
                                               AnalysisResult.project_id == ctx.project.id))
    if r is None:
        raise NotFoundError("No soil/groundwater result for this job")
    return {"id": str(r.id), "params": r.params, "params_hash": r.params_hash,
            "inputs": r.inputs, **r.result}


@router.get("/soil-groundwater-reference")
def reference(ctx: Reader):
    return {"disclaimer": DISCLAIMER, "hsg_scores": gw.HSG_SCORE,
            "geology_class_scores": GEOLOGY_SCORES,
            "drastic": {"weights": gw.DRASTIC_WEIGHTS,
                        "depth_ratings_m": gw.DEPTH_RATINGS[:-1] + [(">30.5", 1)],
                        "slope_ratings_pct": gw.SLOPE_RATINGS[:-1] + [(">18", 1)],
                        "soil_media": gw.SOIL_MEDIA,
                        "source": "Aller et al. (1987), US EPA/600/2-87/035"},
            "class_breaks": gw.CLASS_BREAKS, "class_names": gw.CLASS_NAMES}

