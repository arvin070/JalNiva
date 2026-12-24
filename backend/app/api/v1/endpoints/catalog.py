"""M03 read APIs: administrative boundaries (shared reference layer) and dataset catalogue."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.deps import DB, Auth
from app.core.exceptions import NotFoundError
from app.geo.geometry import WGS84, parse_bbox, parse_geometry, to_db, to_geojson
from app.models.geo import AdministrativeBoundary, Dataset
from app.services.datasets import dataset_out, get_readable, version_out, visible_query
from app.services.layers import feature_collection

router = APIRouter(tags=["reference"])

BOUNDARY_LEVELS = ("country", "state", "district", "taluk", "block", "panchayat", "village",
                   "ward")


def _boundary_feature(b: AdministrativeBoundary, with_geom: bool = True) -> dict:
    return {
        "type": "Feature",
        "id": str(b.id),
        "geometry": to_geojson(b.geom) if with_geom else None,
        "properties": {
            "name": b.name, "level": b.level, "code": b.code,
            "parent_id": str(b.parent_id) if b.parent_id else None, "area_m2": b.area_m2,
            "origin": b.origin, "confidence": b.confidence, "is_demo": b.is_demo,
            "dataset_version_id": str(b.dataset_version_id) if b.dataset_version_id else None,
        },
    }


@router.get("/boundaries")
def list_boundaries(
    auth: Auth, db: DB,
    level: Annotated[str | None, Query()] = None,
    name: Annotated[str | None, Query(max_length=100)] = None,
    bbox: str | None = None,
    geometry: bool = True,
    limit: Annotated[int, Query(ge=1, le=2000)] = 500,
):
    q = select(AdministrativeBoundary)
    if level:
        q = q.where(AdministrativeBoundary.level == level)
    if name:
        q = q.where(AdministrativeBoundary.name.ilike(f"%{name}%"))
    box = parse_bbox(bbox)
    if box:
        q = q.where(func.ST_Intersects(AdministrativeBoundary.geom,
                                       func.ST_MakeEnvelope(*box, WGS84)))
    rows = db.scalars(q.order_by(AdministrativeBoundary.level, AdministrativeBoundary.name)
                      .limit(limit))
    return feature_collection([_boundary_feature(b, geometry) for b in rows],
                              levels=list(BOUNDARY_LEVELS))


@router.get("/boundaries/at")
def boundaries_at(
    auth: Auth, db: DB,
    lon: Annotated[float, Query(ge=-180, le=180)],
    lat: Annotated[float, Query(ge=-90, le=90)],
):
    """Administrative units containing a point (point-in-polygon in PostGIS)."""
    pt = func.ST_GeomFromEWKB(to_db(parse_geometry(
        {"type": "Point", "coordinates": [lon, lat]}, expected="Point")))
    rows = db.scalars(select(AdministrativeBoundary)
                      .where(func.ST_Intersects(AdministrativeBoundary.geom, pt))
                      .order_by(AdministrativeBoundary.area_m2.desc().nulls_last()))
    return feature_collection([_boundary_feature(b, with_geom=False) for b in rows])


@router.get("/boundaries/{boundary_id}")
def get_boundary(boundary_id: uuid.UUID, auth: Auth, db: DB):
    b = db.get(AdministrativeBoundary, boundary_id)
    if b is None:
        raise NotFoundError("Boundary not found")
    return _boundary_feature(b)


@router.get("/datasets")
def list_datasets(
    auth: Auth, db: DB,
    project_id: uuid.UUID | None = None,
    kind: str | None = None,
    include_shared: bool = True,
    include_demo: bool = True,
):
    q = visible_query(db, auth, project_id, include_shared).options(
        selectinload(Dataset.versions))
    if kind:
        q = q.where(Dataset.kind == kind)
    if not include_demo:
        q = q.where(~Dataset.is_demo)
    return [dataset_out(d) for d in db.scalars(q.order_by(Dataset.kind, Dataset.name))]


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: uuid.UUID, auth: Auth, db: DB):
    return dataset_out(get_readable(db, auth, dataset_id), with_versions=True)


@router.get("/datasets/{dataset_id}/versions/{version_id}")
def get_dataset_version(dataset_id: uuid.UUID, version_id: uuid.UUID, auth: Auth, db: DB):
    ds = get_readable(db, auth, dataset_id)
    for v in ds.versions:
        if v.id == version_id:
            return version_out(v)
    raise NotFoundError("Dataset version not found")
