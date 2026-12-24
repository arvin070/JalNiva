"""M06 terrain APIs: run analysis, products, statistics, map layers, elevation queries."""

import uuid
from typing import Annotated

import rasterio
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import FileResponse, Response
from geoalchemy2.shape import to_shape
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.processing import job_out, start_job
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.ingest.storage import ObjectStore
from app.models.geo import TerrainProduct
from app.processing import preview, terrain
from app.processing.terrain_job import PRODUCTS, dem_limitations
from app.services.processing_io import input_version, version_ref

router = APIRouter(prefix="/projects/{project_id}/terrain", tags=["terrain"])

Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Writer = Annotated[ProjectContext, Depends(require_project(Permission.GEODATA_WRITE))]


class TerrainIn(BaseModel):
    dem_version_id: uuid.UUID
    products: list[str] | None = None
    radius_m: float | None = Field(default=None, gt=0, le=5000)
    valley_tpi_m: float = Field(default=1.0, gt=0)
    valley_max_slope_deg: float = Field(default=10.0, gt=0, le=90)
    depression_min_depth_m: float = Field(default=0.5, gt=0)
    contour_interval_m: float | None = Field(default=None, gt=0)
    azimuth: float = Field(default=315.0, ge=0, lt=360)
    altitude: float = Field(default=45.0, gt=0, le=90)


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def run_terrain(body: TerrainIn, request: Request, ctx: Writer, db: DB, settings: Config):
    v = input_version(db, ctx.project, body.dem_version_id, kinds=("dem",), formats=("geotiff",))
    bad = sorted(set(body.products or []) - set(PRODUCTS))
    if bad:
        raise ValidationAppError(f"Unknown products {bad}", details={"known": list(PRODUCTS)})
    job = start_job(db, settings, ctx, request, job_type="terrain",
                    params=body.model_dump(mode="json", exclude_none=True),
                    inputs=[version_ref(v)])
    return job_out(job)


def product_out(tp: TerrainProduct) -> dict:
    return {"id": str(tp.id), "product_type": tp.product_type, "file_format": tp.file_format,
            "units": tp.units, "description": tp.notes, "resolution_m": tp.resolution_m,
            "crs_epsg": tp.crs_epsg, "stats": tp.stats, "parameters": tp.parameters,
            "limitations": tp.limitations, "is_demo": tp.is_demo, "job_id": str(tp.job_id),
            "dem_version_id": str(tp.dataset_version_id), "checksum_sha256": tp.checksum_sha256,
            "footprint": to_shape(tp.footprint).__geo_interface__,
            "created_at": tp.created_at.isoformat()}


def _product(db, ctx: ProjectContext, product_id: uuid.UUID) -> TerrainProduct:
    tp = db.get(TerrainProduct, product_id)
    if tp is None or tp.project_id != ctx.project.id:
        raise NotFoundError("Terrain product not found")
    return tp


@router.get("/products")
def list_products(ctx: Reader, db: DB, job_id: uuid.UUID | None = None,
                  product_type: str | None = None):
    q = select(TerrainProduct).where(TerrainProduct.project_id == ctx.project.id)
    if job_id:
        q = q.where(TerrainProduct.job_id == job_id)
    if product_type:
        q = q.where(TerrainProduct.product_type == product_type)
    return [product_out(t) for t in db.scalars(q.order_by(TerrainProduct.created_at.desc()))]


@router.get("/products/{product_id}")
def get_product(product_id: uuid.UUID, ctx: Reader, db: DB):
    return product_out(_product(db, ctx, product_id))


@router.get("/products/{product_id}/file")
def product_file(product_id: uuid.UUID, ctx: Reader, db: DB, settings: Config):
    tp = _product(db, ctx, product_id)
    path = ObjectStore(settings.storage_dir).resolve(tp.raster_uri)
    media = "application/geo+json" if tp.file_format == "geojson" else "image/tiff"
    return FileResponse(path, media_type=media, filename=path.name,
                        headers={"X-Checksum-SHA256": tp.checksum_sha256 or ""})


@router.get("/products/{product_id}/layer")
def product_layer(product_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
                  max_size: Annotated[int, Query(ge=64, le=2048)] = 1024):
    """Map layer: GeoJSON for contours; for rasters, a PNG overlay URL and its corners."""
    tp = _product(db, ctx, product_id)
    path = ObjectStore(settings.storage_dir).resolve(tp.raster_uri)
    if tp.file_format == "geojson":
        return Response(path.read_bytes(), media_type="application/geo+json")
    _, corners = preview.render_png(path, tp.product_type, max_size)
    return {"type": "image", "coordinates": corners, "crs": "EPSG:4326",
            "url": f"/api/v1/projects/{ctx.project.id}/terrain/products/{tp.id}/preview.png"
                   f"?max_size={max_size}",
            "units": tp.units, "stats": tp.stats, "is_demo": tp.is_demo}


@router.get("/products/{product_id}/preview.png")
def product_png(product_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
                max_size: Annotated[int, Query(ge=64, le=2048)] = 1024):
    tp = _product(db, ctx, product_id)
    if tp.file_format != "geotiff":
        raise ValidationAppError("Only raster products have a PNG preview")
    png, corners = preview.render_png(ObjectStore(settings.storage_dir).resolve(tp.raster_uri),
                                      tp.product_type, max_size)
    return Response(png, media_type="image/png",
                    headers={"X-Image-Corners": str(corners), "Cache-Control": "private"})


@router.get("/statistics")
def statistics(ctx: Reader, db: DB, job_id: uuid.UUID):
    """Summary of one terrain run: elevation, slope classes, aspect sectors, relief."""
    rows = db.scalars(select(TerrainProduct).where(TerrainProduct.project_id == ctx.project.id,
                                                   TerrainProduct.job_id == job_id)).all()
    if not rows:
        raise NotFoundError("No terrain products for this job")
    by = {r.product_type: r for r in rows}
    return {"job_id": str(job_id), "resolution_m": rows[0].resolution_m,
            "crs_epsg": rows[0].crs_epsg,
            "statistics": {k: {"units": r.units, **r.stats} for k, r in by.items()},
            "limitations": rows[0].limitations, "is_demo": rows[0].is_demo}


class Points(BaseModel):
    dem_version_id: uuid.UUID
    points: list[tuple[float, float]] = Field(min_length=1, max_length=1000)


def _elevations(db, ctx, settings, dem_version_id, points):
    v = input_version(db, ctx.project, dem_version_id, kinds=("dem",), formats=("geotiff",))
    path = ObjectStore(settings.storage_dir).resolve(v.storage_uri)
    with rasterio.open(path) as src:
        res = abs(src.res[0]) if src.crs and src.crs.is_projected else None
    results = []
    for lon, lat in points:
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ValidationAppError("Points must be [lon, lat] in degrees")
        results.append({"lon": lon, "lat": lat, **terrain.sample(path, lon, lat)})
    return {"dem": version_ref(v), "units": v.units or "unknown", "results": results,
            "limitations": dem_limitations(v, res, 1)[:3] if res else
            ["DEM is not in a projected CRS; cell size in metres unknown."],
            "method": "nearest cell value and bilinear interpolation of the 4 nearest cell "
                      "centres"}


@router.get("/elevation")
def elevation(ctx: Reader, db: DB, settings: Config, dem_version_id: uuid.UUID,
              lon: Annotated[float, Query(ge=-180, le=180)],
              lat: Annotated[float, Query(ge=-90, le=90)]):
    return _elevations(db, ctx, settings, dem_version_id, [(lon, lat)])


@router.post("/elevation")
def elevation_batch(body: Points, ctx: Reader, db: DB, settings: Config):
    return _elevations(db, ctx, settings, body.dem_version_id, body.points)
