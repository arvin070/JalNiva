"""M03 GeoJSON layer APIs and spatial queries. Every query is filtered to one project."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request, status
from geoalchemy2 import Geography
from sqlalchemy import cast, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import DB, ProjectContext, require_project
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission, has_permission
from app.geo.geometry import WGS84, parse_bbox, parse_geometry, to_db
from app.models.geo import (
    AdministrativeBoundary,
    CandidateSite,
    DrainageLine,
    HazardZone,
    LandParcel,
    Survey,
    Watershed,
)
from app.services import audit
from app.services.layers import LAYERS, LayerSpec, apply_feature, feature_collection, get_layer
from app.services.layers import to_feature as _to_feature

router = APIRouter(prefix="/projects/{project_id}", tags=["geodata"])

ReadProject = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Verifier = Annotated[ProjectContext, Depends(require_project(Permission.SURVEY_VERIFY))]
MAX_FEATURES = 5000


def _scope(spec: LayerSpec, project_id: uuid.UUID):
    col = spec.model.project_id
    if spec.shared_reference:
        return or_(col == project_id, col.is_(None))
    return col == project_id


def _geom(spec: LayerSpec):
    return getattr(spec.model, spec.geom_attr)


def _get_row(db: Session, spec: LayerSpec, ctx: ProjectContext, fid: uuid.UUID, write: bool):
    row = db.get(spec.model, fid)
    visible = row is not None and (
        row.project_id == ctx.project.id or (spec.shared_reference and row.project_id is None)
    )
    if not visible:
        raise NotFoundError("Feature not found")
    if write and row.project_id != ctx.project.id:
        raise ForbiddenError("Shared reference features cannot be changed from a project")
    return row


RESTRICTED_LAYERS = {"land-parcels"}  # cadastral records (M17)


def _require_read(ctx: ProjectContext, spec: LayerSpec) -> None:
    if spec.name in RESTRICTED_LAYERS and not has_permission(
            ctx.role, Permission.DATASET_READ_RESTRICTED):
        raise ForbiddenError(f"Your project role cannot read '{spec.name}' (restricted)")


def _require_write(ctx: ProjectContext, spec: LayerSpec) -> None:
    if spec.write is None:
        raise ValidationAppError(f"Layer '{spec.name}' is read-only")
    if not has_permission(ctx.role, spec.write):
        raise ForbiddenError(f"Your project role cannot edit '{spec.name}'")


# ---- layer CRUD -------------------------------------------------------------------------


@router.get("/layers")
def list_layers(ctx: ReadProject, db: DB):
    out = []
    for spec in LAYERS.values():
        count = db.scalar(select(func.count()).select_from(spec.model)
                          .where(_scope(spec, ctx.project.id)))
        out.append({"name": spec.name, "geometry_type": spec.geom_type, "count": count,
                    "writable": spec.write is not None and has_permission(ctx.role, spec.write)})
    return out


@router.get("/layers/{layer}")
def get_features(
    layer: str, ctx: ReadProject, db: DB,
    bbox: Annotated[str | None, Query(description="minLon,minLat,maxLon,maxLat")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_FEATURES)] = 1000,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    spec = get_layer(layer)
    _require_read(ctx, spec)
    q = select(spec.model).where(_scope(spec, ctx.project.id))
    box = parse_bbox(bbox)
    if box:
        q = q.where(func.ST_Intersects(_geom(spec), func.ST_MakeEnvelope(*box, WGS84)))
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(spec.model.created_at, spec.model.id).offset(offset).limit(limit))
    return feature_collection([_to_feature(spec, r) for r in rows], layer=spec.name,
                              crs="EPSG:4326", total=total, offset=offset, limit=limit)


@router.post("/layers/{layer}", status_code=status.HTTP_201_CREATED)
def create_features(
    layer: str, request: Request, db: DB,
    body: Annotated[dict[str, Any], Body(description="GeoJSON Feature or FeatureCollection")],
    ctx: ReadProject, repair: bool = False,
):
    spec = get_layer(layer)
    _require_write(ctx, spec)
    features = body.get("features") if body.get("type") == "FeatureCollection" else [body]
    if not isinstance(features, list) or not features:
        raise ValidationAppError("No features supplied")
    if len(features) > MAX_FEATURES:
        raise ValidationAppError(f"At most {MAX_FEATURES} features per request")

    rows = []
    for i, feature in enumerate(features):
        try:
            rows.append(apply_feature(db, spec, ctx.project, feature, user_id=ctx.auth.user.id,
                                      repair=repair))
        except ValidationAppError as exc:
            db.rollback()
            raise ValidationAppError(f"Feature {i}: {exc.message}", details=exc.details) from exc
    db.flush()
    audit.record(db, "geodata.create", actor=ctx.auth.user, request=request, entity_type=layer,
                 organization_id=ctx.project.organization_id, project_id=ctx.project.id,
                 details={"count": len(rows), "repair": repair,
                          "ids": [str(r.id) for r in rows[:50]]})
    db.commit()
    return feature_collection([_to_feature(spec, r) for r in rows], layer=spec.name)


@router.get("/layers/{layer}/{feature_id}")
def get_feature(layer: str, feature_id: uuid.UUID, ctx: ReadProject, db: DB):
    spec = get_layer(layer)
    _require_read(ctx, spec)
    return _to_feature(spec, _get_row(db, spec, ctx, feature_id, write=False))


@router.patch("/layers/{layer}/{feature_id}")
def update_feature(layer: str, feature_id: uuid.UUID, request: Request, ctx: ReadProject,
                   db: DB, body: Annotated[dict[str, Any], Body()], repair: bool = False):
    spec = get_layer(layer)
    _require_write(ctx, spec)
    row = _get_row(db, spec, ctx, feature_id, write=True)
    apply_feature(db, spec, ctx.project, {"type": "Feature", **body}, row=row, repair=repair)
    audit.record(db, "geodata.update", actor=ctx.auth.user, request=request, entity_type=layer,
                 entity_id=row.id, organization_id=ctx.project.organization_id,
                 project_id=ctx.project.id,
                 details={"fields": sorted((body.get("properties") or {}).keys()),
                          "geometry_changed": body.get("geometry") is not None})
    db.commit()
    return _to_feature(spec, row)


@router.delete("/layers/{layer}/{feature_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_feature(layer: str, feature_id: uuid.UUID, request: Request, ctx: ReadProject,
                   db: DB):
    spec = get_layer(layer)
    _require_write(ctx, spec)
    row = _get_row(db, spec, ctx, feature_id, write=True)
    snapshot = _to_feature(spec, row)
    db.delete(row)
    audit.record(db, "geodata.delete", actor=ctx.auth.user, request=request, entity_type=layer,
                 entity_id=feature_id, organization_id=ctx.project.organization_id,
                 project_id=ctx.project.id, details={"feature": snapshot})
    db.commit()


@router.post("/layers/surveys/{feature_id}/verify")
def verify_survey(feature_id: uuid.UUID, request: Request, db: DB, ctx: Verifier):
    spec = LAYERS["surveys"]
    survey: Survey = _get_row(db, spec, ctx, feature_id, write=True)
    if survey.created_by_id == ctx.auth.user.id:
        raise ForbiddenError("A survey cannot be verified by the person who submitted it")
    survey.status = "verified"
    survey.verified_by_id = ctx.auth.user.id
    audit.record(db, "survey.verify", actor=ctx.auth.user, request=request,
                 entity_type="survey", entity_id=survey.id,
                 organization_id=ctx.project.organization_id, project_id=ctx.project.id)
    db.commit()
    return _to_feature(spec, survey)


# ---- spatial queries --------------------------------------------------------------------


def _point(lon: float, lat: float):
    geom = parse_geometry({"type": "Point", "coordinates": [lon, lat]}, expected="Point")
    return func.ST_GeomFromEWKB(to_db(geom))


@router.post("/spatial/intersects")
def intersects(
    ctx: ReadProject, db: DB,
    geometry: Annotated[dict[str, Any], Body(embed=True)],
    layers: Annotated[list[str] | None, Body(embed=True)] = None,
    limit: Annotated[int, Body(embed=True, ge=1, le=MAX_FEATURES)] = 1000,
):
    """Features of each requested layer that intersect a GeoJSON geometry."""
    gtype = geometry.get("type") if isinstance(geometry, dict) else None
    shape = parse_geometry(geometry, expected=gtype if gtype in (
        "Point", "LineString", "Polygon", "MultiPolygon") else "Polygon")
    probe = func.ST_GeomFromEWKB(to_db(shape))
    result = {}
    for name in layers or list(LAYERS):
        spec = get_layer(name)
        if spec.name in RESTRICTED_LAYERS and not has_permission(
                ctx.role, Permission.DATASET_READ_RESTRICTED):
            continue
        rows = db.scalars(select(spec.model).where(
            _scope(spec, ctx.project.id), func.ST_Intersects(_geom(spec), probe)
        ).limit(limit))
        result[name] = feature_collection([_to_feature(spec, r) for r in rows])
    return result


@router.get("/spatial/nearby")
def nearby(
    ctx: ReadProject, db: DB,
    lon: Annotated[float, Query(ge=-180, le=180)],
    lat: Annotated[float, Query(ge=-90, le=90)],
    layer: str,
    radius_m: Annotated[float, Query(gt=0, le=50_000)] = 1000,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
):
    """Features within radius_m of a point, nearest first. Distances are geodesic metres."""
    spec = get_layer(layer)
    _require_read(ctx, spec)
    point = cast(_point(lon, lat), Geography(srid=WGS84))
    geog = cast(_geom(spec), Geography(srid=WGS84))
    distance = func.ST_Distance(geog, point)
    rows = db.execute(
        select(spec.model, distance.label("distance_m"))
        .where(_scope(spec, ctx.project.id), func.ST_DWithin(geog, point, radius_m))
        .order_by(distance).limit(limit)
    ).all()
    return feature_collection(
        [_to_feature(spec, r, {"distance_m": round(d, 2)}) for r, d in rows],
        layer=spec.name, center=[lon, lat], radius_m=radius_m,
    )


@router.get("/candidate-sites/{site_id}/context")
def site_context(site_id: uuid.UUID, ctx: ReadProject, db: DB):
    """Spatial context of a candidate site, all computed in PostGIS:
    containing watershed, parcels, hazard zones, admin units and the nearest drainage line.
    """
    site = db.get(CandidateSite, site_id)
    if site is None or site.project_id != ctx.project.id:
        raise NotFoundError("Candidate site not found")
    pid = ctx.project.id
    # Reference the stored geometry in SQL rather than re-binding the loaded WKB value.
    pt = select(CandidateSite.geom).where(CandidateSite.id == site.id).scalar_subquery()

    def contains(spec_name: str, model):
        spec = LAYERS[spec_name]
        where = [func.ST_Intersects(model.geom, pt), _scope(spec, pid)]
        return [_to_feature(spec, r) for r in db.scalars(select(model).where(*where))]

    geog = cast(DrainageLine.geom, Geography(srid=WGS84))
    site_geog = cast(pt, Geography(srid=WGS84))
    # Exact geodesic ordering (no planar KNN shortcut): project drainage layers are small.
    dist = func.ST_Distance(geog, site_geog)
    nearest = db.execute(
        select(DrainageLine, dist.label("d")).where(DrainageLine.project_id == pid)
        .order_by(dist, DrainageLine.id).limit(1)
    ).all()

    admin = db.scalars(select(AdministrativeBoundary)
                       .where(func.ST_Intersects(AdministrativeBoundary.geom, pt))).all()
    return {
        "site": _to_feature(LAYERS["candidate-sites"], site),
        "watersheds": contains("watersheds", Watershed),
        "land_parcels": contains("land-parcels", LandParcel) if has_permission(
            ctx.role, Permission.DATASET_READ_RESTRICTED) else "restricted",
        "hazard_zones": contains("hazard-zones", HazardZone),
        "administrative_units": [
            {"id": str(a.id), "name": a.name, "level": a.level, "code": a.code} for a in admin
        ],
        "nearest_drainage": (
            {"feature": _to_feature(LAYERS["drainage-lines"], nearest[0][0]),
             "distance_m": round(nearest[0][1], 2)} if nearest else None
        ),
        "method": "PostGIS ST_Intersects (EPSG:4326) and geodesic ST_Distance (metres)",
    }

