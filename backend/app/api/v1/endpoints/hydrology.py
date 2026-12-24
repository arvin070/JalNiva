"""M07 hydrology APIs: flow model, watershed delineation and watershed queries."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from geoalchemy2.shape import to_shape
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.processing import job_out, start_job
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.geo.geometry import parse_geometry, to_db
from app.models.geo import Watershed, WatershedLink
from app.processing.hydrology_job import flow_inputs
from app.services.processing_io import input_version, version_ref

router = APIRouter(prefix="/projects/{project_id}", tags=["hydrology"])

Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Writer = Annotated[ProjectContext, Depends(require_project(Permission.GEODATA_WRITE))]


class FlowIn(BaseModel):
    dem_version_id: uuid.UUID


@router.post("/hydrology/flow", status_code=status.HTTP_202_ACCEPTED)
def run_flow(body: FlowIn, request: Request, ctx: Writer, db: DB, settings: Config):
    v = input_version(db, ctx.project, body.dem_version_id, kinds=("dem",), formats=("geotiff",))
    return job_out(start_job(db, settings, ctx, request, job_type="flow",
                             params=body.model_dump(mode="json"), inputs=[version_ref(v)]))


class OutletIn(BaseModel):
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    name: str | None = Field(default=None, max_length=200)


class WatershedsIn(BaseModel):
    flow_job_id: uuid.UUID
    outlets: list[OutletIn] | None = Field(
        default=None, max_length=200,
        description="User outlets. Omit for automatic basin outlets (flow leaving the DEM).")
    snap_distance_m: float | None = Field(default=None, ge=0, le=5000)
    snap_min_area_km2: float = Field(default=0.05, gt=0)
    basin_min_area_km2: float = Field(default=1.0, gt=0)
    max_basins: int = Field(default=20, ge=1, le=500)
    subwatersheds: bool = False
    sub_min_area_km2: float = Field(default=0.5, gt=0)
    max_subwatersheds: int = Field(default=200, ge=1, le=1000)
    replace_previous: bool = False


@router.post("/hydrology/watersheds", status_code=status.HTTP_202_ACCEPTED)
def delineate(body: WatershedsIn, request: Request, ctx: Writer, db: DB, settings: Config):
    fi = flow_inputs(db, ctx.project.id, body.flow_job_id)
    v = input_version(db, ctx.project, fi["dem_version_id"])
    return job_out(start_job(db, settings, ctx, request, job_type="watersheds",
                             params=body.model_dump(mode="json", exclude_none=True),
                             inputs=[version_ref(v)]))


def ws_feature(w: Watershed, geometry: Literal["total", "incremental"] = "total") -> dict:
    g = w.incremental_geom if geometry == "incremental" else w.geom
    return {
        "type": "Feature", "id": str(w.id),
        "geometry": to_shape(g).__geo_interface__ if g is not None else None,
        "properties": {
            "name": w.name, "code": w.code, "level": w.level, "origin": w.origin,
            "area_km2": round((w.area_m2 or 0) / 1e6, 4),
            "incremental_area_km2": round((w.incremental_area_m2 or 0) / 1e6, 4)
            if w.incremental_area_m2 is not None else None,
            "parent_id": str(w.parent_id) if w.parent_id else None,
            "is_complete": w.is_complete, "flags": w.flags,
            "elevation_stats": w.elevation_stats, "drainage_meta": w.drainage_meta,
            "outlet": to_shape(w.outlet).__geo_interface__ if w.outlet is not None else None,
            "is_demo": w.is_demo, "job_id": str(w.job_id) if w.job_id else None,
        },
    }


def _ws(db, ctx: ProjectContext, wid: uuid.UUID) -> Watershed:
    w = db.get(Watershed, wid)
    if w is None or w.project_id != ctx.project.id:
        raise NotFoundError("Watershed not found")
    return w


@router.get("/watersheds")
def list_watersheds(ctx: Reader, db: DB, job_id: uuid.UUID | None = None,
                    level: str | None = None,
                    geometry: Literal["total", "incremental"] = "total"):
    q = select(Watershed).where(Watershed.project_id == ctx.project.id)
    if job_id:
        q = q.where(Watershed.job_id == job_id)
    if level:
        q = q.where(Watershed.level == level)
    rows = db.scalars(q.order_by(Watershed.area_m2.desc())).all()
    return {"type": "FeatureCollection", "crs": "EPSG:4326",
            "features": [ws_feature(w, geometry) for w in rows]}


@router.get("/watersheds/at")
def watershed_at(ctx: Reader, db: DB, job_id: uuid.UUID,
                 lon: Annotated[float, Query(ge=-180, le=180)],
                 lat: Annotated[float, Query(ge=-90, le=90)]):
    """The sub-watershed (incremental unit) containing a point, and its downstream chain."""
    pt = func.ST_GeomFromEWKB(to_db(parse_geometry(
        {"type": "Point", "coordinates": [lon, lat]}, expected="Point")))
    w = db.scalar(select(Watershed).where(
        Watershed.project_id == ctx.project.id, Watershed.job_id == job_id,
        func.ST_Intersects(Watershed.incremental_geom, pt)))
    if w is None:
        raise NotFoundError("No delineated watershed contains this point")
    return {"watershed": ws_feature(w, "incremental"),
            "downstream": [ws_feature(x) for x in _chain(db, w.id, "downstream")]}


def _chain(db, wid: uuid.UUID, direction: Literal["upstream", "downstream"]) -> list:
    """Recursive walk of watershed_links (cycle-safe)."""
    a, b = ("downstream_id", "upstream_id") if direction == "upstream" else \
        ("upstream_id", "downstream_id")
    ids = db.execute(text(f"""
        WITH RECURSIVE walk(id, depth, path) AS (
            SELECT {b}, 1, ARRAY[{a}] FROM watershed_links WHERE {a} = :wid
            UNION ALL
            SELECT l.{b}, w.depth + 1, w.path || l.{a}
            FROM watershed_links l JOIN walk w ON l.{a} = w.id
            WHERE NOT l.{b} = ANY(w.path)
        ) SELECT id, min(depth) d FROM walk GROUP BY id ORDER BY d
    """), {"wid": wid}).all()
    rows = {w.id: w for w in db.scalars(select(Watershed).where(
        Watershed.id.in_([i for i, _ in ids])))}
    return [rows[i] for i, _ in ids if i in rows]


@router.get("/watersheds/{watershed_id}")
def get_watershed(watershed_id: uuid.UUID, ctx: Reader, db: DB):
    w = _ws(db, ctx, watershed_id)
    up = db.scalars(select(WatershedLink.upstream_id)
                    .where(WatershedLink.downstream_id == w.id)).all()
    f = ws_feature(w)
    f["properties"]["direct_upstream_ids"] = [str(i) for i in up]
    f["properties"]["incremental_geometry"] = (to_shape(w.incremental_geom).__geo_interface__
                                               if w.incremental_geom is not None else None)
    return f


@router.get("/watersheds/{watershed_id}/upstream")
def upstream(watershed_id: uuid.UUID, ctx: Reader, db: DB):
    w = _ws(db, ctx, watershed_id)
    return {"type": "FeatureCollection",
            "features": [ws_feature(x, "incremental") for x in _chain(db, w.id, "upstream")]}


@router.get("/watersheds/{watershed_id}/downstream")
def downstream(watershed_id: uuid.UUID, ctx: Reader, db: DB):
    w = _ws(db, ctx, watershed_id)
    return {"type": "FeatureCollection",
            "features": [ws_feature(x) for x in _chain(db, w.id, "downstream")]}

