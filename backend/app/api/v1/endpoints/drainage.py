"""M08 drainage APIs: run extraction, network/nodes, tracing, summary, map layers."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import Response
from geoalchemy2.shape import to_shape
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.processing import job_out, start_job
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.ingest.storage import ObjectStore
from app.models.geo import DrainageLine, DrainageNode, TerrainProduct
from app.models.processing import ProcessingJob
from app.processing.hydrology_job import flow_inputs
from app.services.processing_io import input_version, version_ref

router = APIRouter(prefix="/projects/{project_id}/drainage", tags=["drainage"])

Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Writer = Annotated[ProjectContext, Depends(require_project(Permission.GEODATA_WRITE))]


class DrainageIn(BaseModel):
    flow_job_id: uuid.UUID
    threshold_km2: float = Field(default=0.5, gt=0, le=10000,
                                 description="Upstream area at which a channel starts")
    watershed_job_id: uuid.UUID | None = None
    compare_reference: bool = True
    reference_dataset_version_id: uuid.UUID | None = None
    tolerance_m: float | None = Field(default=None, gt=0, le=2000)
    corridor_width_per_order_m: float = Field(default=30.0, gt=0, le=1000)
    corridor_min_order: int = Field(default=1, ge=1, le=12)
    zone_orders: list[int] = Field(default=[1, 2, 3], min_length=1)
    zone_slope_pct: tuple[float, float] = (0.5, 10.0)
    zone_upstream_area_km2: tuple[float, float] = (0.1, 25.0)


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def run(body: DrainageIn, request: Request, ctx: Writer, db: DB, settings: Config):
    fi = flow_inputs(db, ctx.project.id, body.flow_job_id)
    if body.watershed_job_id:
        wj = db.get(ProcessingJob, body.watershed_job_id)
        if wj is None or wj.project_id != ctx.project.id or wj.job_type != "watersheds":
            raise ValidationAppError("watershed_job_id must be a watersheds job of this project")
    v = input_version(db, ctx.project, fi["dem_version_id"])
    return job_out(start_job(db, settings, ctx, request, job_type="drainage",
                             params=body.model_dump(mode="json", exclude_none=True),
                             inputs=[version_ref(v)]))


def _job(db, ctx, job_id) -> ProcessingJob:
    job = db.get(ProcessingJob, job_id)
    if job is None or job.project_id != ctx.project.id or job.job_type != "drainage":
        raise NotFoundError("Drainage job not found")
    return job


def seg_feature(s: DrainageLine) -> dict:
    return {"type": "Feature", "id": str(s.id), "geometry": to_shape(s.geom).__geo_interface__,
            "properties": {"segment_key": s.segment_key, "strahler_order": s.stream_order,
                           "shreve_magnitude": s.shreve_magnitude, "length_m": s.length_m,
                           "upstream_area_km2": s.upstream_area_km2,
                           "channel_slope_pct": s.channel_slope_pct,
                           "reference_match_fraction": s.reference_match_fraction,
                           "from_node_id": str(s.from_node_id) if s.from_node_id else None,
                           "to_node_id": str(s.to_node_id) if s.to_node_id else None,
                           "downstream_line_id": str(s.downstream_line_id)
                           if s.downstream_line_id else None, "is_demo": s.is_demo}}


@router.get("/summary")
def summary(ctx: Reader, db: DB, job_id: uuid.UUID):
    job = _job(db, ctx, job_id)
    return {"job_id": str(job.id), "status": job.status, "params": job.params,
            **(job.outputs or {}), "warnings": job.warnings}


@router.get("/network")
def network(ctx: Reader, db: DB, job_id: uuid.UUID, min_order: int = 1):
    _job(db, ctx, job_id)
    rows = db.scalars(select(DrainageLine).where(
        DrainageLine.job_id == job_id, DrainageLine.project_id == ctx.project.id,
        DrainageLine.stream_order >= min_order).order_by(DrainageLine.segment_key))
    return {"type": "FeatureCollection", "crs": "EPSG:4326",
            "features": [seg_feature(s) for s in rows]}


@router.get("/nodes")
def nodes(ctx: Reader, db: DB, job_id: uuid.UUID,
          node_type: Literal["source", "confluence", "outlet"] | None = None):
    _job(db, ctx, job_id)
    q = select(DrainageNode).where(DrainageNode.job_id == job_id,
                                   DrainageNode.project_id == ctx.project.id)
    if node_type:
        q = q.where(DrainageNode.node_type == node_type)
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "id": str(n.id), "geometry": to_shape(n.geom).__geo_interface__,
         "properties": {"node_type": n.node_type, "strahler_order": n.stream_order,
                        "upstream_area_km2": n.upstream_area_km2, "elevation_m": n.elevation_m}}
        for n in db.scalars(q)]}


def _trace(db, seg_id: uuid.UUID, direction: str) -> list[DrainageLine]:
    if direction == "downstream":
        sql = """WITH RECURSIVE t(id, depth, path) AS (
                   SELECT downstream_line_id, 1, ARRAY[id] FROM drainage_lines WHERE id = :sid
                   UNION ALL
                   SELECT d.downstream_line_id, t.depth + 1, t.path || d.id
                   FROM drainage_lines d JOIN t ON d.id = t.id
                   WHERE d.downstream_line_id IS NOT NULL AND NOT d.id = ANY(t.path)
                 ) SELECT id, depth FROM t WHERE id IS NOT NULL ORDER BY depth"""
    else:
        sql = """WITH RECURSIVE t(id, depth, path) AS (
                   SELECT id, 1, ARRAY[downstream_line_id] FROM drainage_lines
                   WHERE downstream_line_id = :sid
                   UNION ALL
                   SELECT d.id, t.depth + 1, t.path || d.downstream_line_id
                   FROM drainage_lines d JOIN t ON d.downstream_line_id = t.id
                   WHERE NOT d.id = ANY(t.path)
                 ) SELECT id, depth FROM t ORDER BY depth"""
    ids = [r[0] for r in db.execute(text(sql), {"sid": seg_id})]
    rows = {s.id: s for s in db.scalars(select(DrainageLine).where(DrainageLine.id.in_(ids)))}
    return [rows[i] for i in ids if i in rows]


@router.get("/segments/{segment_id}/{direction}")
def trace(segment_id: uuid.UUID, direction: Literal["upstream", "downstream"], ctx: Reader,
          db: DB):
    seg = db.get(DrainageLine, segment_id)
    if seg is None or seg.project_id != ctx.project.id or seg.job_id is None:
        raise NotFoundError("Derived stream segment not found")
    found = _trace(db, seg.id, direction)
    return {"type": "FeatureCollection", "start": seg_feature(seg),
            "total_length_m": round(sum(s.length_m or 0 for s in found), 2),
            "features": [seg_feature(s) for s in found]}


@router.get("/layers/{name}")
def layer(name: Literal["stream_network", "drainage_corridors", "intervention_zones"],
          ctx: Reader, db: DB, settings: Config, job_id: uuid.UUID):
    _job(db, ctx, job_id)
    tp = db.scalar(select(TerrainProduct).where(TerrainProduct.job_id == job_id,
                                                TerrainProduct.product_type == name))
    if tp is None:
        raise NotFoundError("Layer not found")
    data = ObjectStore(settings.storage_dir).resolve(tp.raster_uri).read_bytes()
    return Response(data, media_type="application/geo+json",
                    headers={"Content-Disposition": f'inline; filename="{name}.geojson"',
                             "X-Checksum-SHA256": tp.checksum_sha256 or ""})
