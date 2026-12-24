"""Turn a stored file into a dataset version, run download jobs, load vector features."""

import shutil
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
import pyogrio
import rasterio
import shapely
from geoalchemy2.shape import from_shape
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.exceptions import AppError, ValidationAppError
from app.core.logging import get_logger
from app.geo.crs import area_m2, length_m
from app.ingest import http
from app.ingest.formats import DataKind, check_allowed, detect_format
from app.ingest.inspect import inspect_file
from app.ingest.sources import FetchContext, FetchedFile, get_adapter, new_work_dir
from app.ingest.storage import ObjectStore, StoredObject
from app.models.geo import (
    AdministrativeBoundary,
    Dataset,
    DatasetVersion,
    DrainageLine,
    EnvironmentalFeature,
    HazardZone,
    LandParcel,
)
from app.models.ingest import IngestJob
from app.models.project import Project

log = get_logger(__name__)


def store_for(settings: Settings) -> ObjectStore:
    return ObjectStore(settings.storage_dir)


def _now() -> datetime:
    return datetime.now(UTC)


def _versions_lib() -> dict[str, str]:
    return {"gdal": rasterio.__gdal_version__, "rasterio": rasterio.__version__,
            "pyogrio": pyogrio.__version__}


def create_version(
    db: Session, store: ObjectStore, dataset: Dataset, obj: StoredObject, *,
    method: str, user_id: uuid.UUID | None, provided: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None, source_urls: list[str] | None = None,
    extra_metadata: dict[str, Any] | None = None, extra_flags: list[str] | None = None,
    extra_lineage: dict[str, Any] | None = None,
) -> tuple[DatasetVersion, bool]:
    """Inspect a stored object and record it as the dataset's next version.

    Returns (version, created). Re-sending identical bytes returns the existing version.
    """
    provided = provided or {}
    existing = db.scalar(select(DatasetVersion).where(
        DatasetVersion.dataset_id == dataset.id, DatasetVersion.checksum_sha256 == obj.sha256))
    if existing:
        return existing, False

    kind = DataKind(dataset.kind)
    fmt = detect_format(obj.path, obj.file_name)
    check_allowed(kind, fmt)
    info = inspect_file(obj.path, fmt, kind, options)

    db.execute(select(Dataset.id).where(Dataset.id == dataset.id).with_for_update())
    number = (db.scalar(select(func.max(DatasetVersion.version))
                        .where(DatasetVersion.dataset_id == dataset.id)) or 0) + 1
    flags = [*info.quality_flags, *(extra_flags or [])]
    if dataset.is_demo:
        flags.append("demonstration_data")
    version = DatasetVersion(
        dataset_id=dataset.id, version=number, status="ready",
        storage_uri=store.uri(obj), file_format=fmt.value, file_name=obj.file_name,
        size_bytes=obj.size_bytes, checksum_sha256=obj.sha256, source_crs=info.source_crs,
        footprint=from_shape(info.footprint, srid=4326) if info.footprint else None,
        resolution_m=info.resolution_m, feature_count=info.feature_count,
        units=provided.get("units") or info.units,
        acquired_at=provided.get("acquired_at"),
        period_start=info.period_start, period_end=info.period_end,
        # Confidence and accuracy are recorded only when the submitter states them.
        confidence=provided.get("confidence"),
        positional_accuracy_m=provided.get("positional_accuracy_m"),
        completeness_pct=info.completeness_pct, quality_flags=flags,
        quality_notes=provided.get("quality_notes"),
        lineage={"method": method, "source_urls": source_urls or [],
                 "inspected_with": _versions_lib(), "ingested_at": _now().isoformat(),
                 "options": options or {}, **(extra_lineage or {})},
        metadata_={**info.metadata, **(extra_metadata or {}),
                   **({"authorization_reference": provided["authorization_reference"]}
                      if provided.get("authorization_reference") else {})},
        created_by_id=user_id,
    )
    db.add(version)
    db.flush()
    return version, True


# ---- download jobs ----------------------------------------------------------------------


def run_download_job(job_id: uuid.UUID, settings: Settings, factory: sessionmaker) -> None:
    """Executes a queued download job in its own session (FastAPI background task)."""
    with factory() as db:
        job = db.get(IngestJob, job_id)
        if job is None or job.status != "queued":
            return
        job.status, job.started_at = "running", _now()
        job.add_log("started")
        db.commit()
        store = store_for(settings)
        work = new_work_dir(store.root)
        try:
            dataset = db.get(Dataset, job.dataset_id)
            adapter = get_adapter(job.source)
            bbox = tuple(job.params["bbox"])
            with http.client_factory(settings) as client:
                ctx = FetchContext(client, store.cache_dir, work, settings, bbox)
                fetched: FetchedFile = adapter.fetch(job.product, job.params, ctx)
            job.progress = 0.7
            job.add_log(f"fetched {len(fetched.source_urls)} resource(s), "
                        f"{fetched.cache_hits} from cache")
            obj = store.put_file(fetched.path, fetched.file_name,
                                 settings.max_upload_mb * 1024 * 1024)
            version, created = create_version(
                db, store, dataset, obj, method=f"download:{adapter.id}/{job.product}",
                user_id=job.created_by_id, source_urls=fetched.source_urls,
                provided={"acquired_at": _now(), **job.params.get("provided", {})},
                extra_metadata={"source_adapter": adapter.id, "product": job.product,
                                "request_bbox": list(bbox), **fetched.metadata},
                extra_flags=fetched.quality_flags,
            )
            job.dataset_version_id = version.id
            job.result = {"version": version.version, "created": created,
                          "checksum_sha256": version.checksum_sha256,
                          "cache_hits": fetched.cache_hits}
            job.status, job.progress = "succeeded", 1.0
            job.add_log("new version created" if created else "unchanged: identical content")
        except Exception as exc:
            db.rollback()
            job = db.get(IngestJob, job_id)
            job.status = "failed"
            job.error = exc.message if isinstance(exc, AppError) else f"{type(exc).__name__}"
            job.add_log(f"failed: {job.error}")
            if not isinstance(exc, AppError):
                log.exception("download_job_failed", extra={"job_id": str(job_id)})
        finally:
            job.finished_at = _now()
            db.commit()
            shutil.rmtree(work, ignore_errors=True)


# ---- loading vector features into analysis tables -------------------------------------


def _read_vector(store: ObjectStore, version: DatasetVersion) -> gpd.GeoDataFrame:
    path = store.resolve(version.storage_uri)
    src = f"/vsizip/{path}/{version.metadata_['shapefile']}" \
        if version.file_format == "shp_zip" else str(path)
    gdf = gpd.read_file(src, engine="pyogrio")
    if gdf.crs is None:
        if version.file_format in ("geojson", "kml"):
            gdf = gdf.set_crs(4326)
        else:
            raise ValidationAppError("Dataset has no CRS; cannot place it on the map")
    return gdf.to_crs(4326)


def _clean(geom, polygonal: bool) -> tuple[list, bool]:
    if geom is None or geom.is_empty:
        return [], False
    geom = shapely.force_2d(geom)
    repaired = not geom.is_valid
    if repaired:
        geom = shapely.make_valid(geom)
    parts = list(getattr(geom, "geoms", [geom]))
    if polygonal:
        polys = [p for g in parts for p in getattr(g, "geoms", [g]) if isinstance(p, Polygon)]
        return ([MultiPolygon(polys)] if polys else []), repaired
    lines = [p for g in parts for p in (g.geoms if isinstance(g, MultiLineString) else [g])
             if isinstance(p, LineString) and len(p.coords) >= 2]
    return lines, repaired


def load_boundaries(db: Session, store: ObjectStore, version: DatasetVersion, *, level: str,
                    name_field: str, code_field: str | None, user_id) -> dict[str, int]:
    gdf = _read_vector(store, version)
    for f in (name_field, code_field):
        if f and f not in gdf.columns:
            raise ValidationAppError(f"Field '{f}' not in data",
                                     details={"fields": [c for c in gdf.columns
                                                         if c != "geometry"]})
    is_demo = version.dataset.is_demo
    created = repaired = skipped = 0
    for _, row in gdf.iterrows():
        geoms, fixed = _clean(row.geometry, polygonal=True)
        if not geoms:
            skipped += 1
            continue
        repaired += fixed
        db.add(AdministrativeBoundary(
            name=str(row[name_field]), level=level,
            code=str(row[code_field]) if code_field and row[code_field] is not None else None,
            area_m2=area_m2(geoms[0]), geom=from_shape(geoms[0], srid=4326),
            dataset_version_id=version.id, origin="import", is_demo=is_demo,
            created_by_id=user_id))
        created += 1
    return {"created": created, "repaired": repaired, "skipped": skipped}


def load_drainage(db: Session, store: ObjectStore, version: DatasetVersion, project: Project, *,
                  name_field: str | None, order_field: str | None, user_id) -> dict[str, int]:
    gdf = _read_vector(store, version)
    is_demo = version.dataset.is_demo
    created = repaired = skipped = 0
    for _, row in gdf.iterrows():
        lines, fixed = _clean(row.geometry, polygonal=False)
        if not lines:
            skipped += 1
            continue
        repaired += fixed
        order = None
        if order_field and order_field in gdf.columns and row[order_field] is not None:
            try:
                order = int(row[order_field])
            except (TypeError, ValueError):
                order = None
        for line in lines:
            db.add(DrainageLine(
                project_id=project.id,
                name=str(row[name_field]) if name_field and name_field in gdf.columns
                and row[name_field] is not None else None,
                stream_order=order, length_m=length_m(line, project.metric_crs_epsg),
                geom=from_shape(line, srid=4326), dataset_version_id=version.id,
                origin="import", is_demo=is_demo, created_by_id=user_id))
            created += 1
    return {"created": created, "repaired": repaired, "skipped": skipped}


HAZARD_TYPES = ("flood", "landslide", "coastal_erosion", "storm_surge", "salinity_intrusion",
                "drought", "other")
SEVERITIES = ("low", "moderate", "high", "very_high")


def load_hazards(db: Session, store: ObjectStore, version: DatasetVersion,
                 project_id, *, type_field: str | None, hazard_type: str | None,
                 severity_field: str | None, severity_map: dict[str, str] | None,
                 user_id) -> dict[str, int]:
    """Load an authorised hazard map into hazard_zones (shared when the dataset is shared).
    Severity comes only from the map's own attribute (optionally recoded); it is left
    empty, not guessed, when the map has none."""
    gdf = _read_vector(store, version)
    severity_map = {str(k): v for k, v in (severity_map or {}).items()}
    bad = [v for v in severity_map.values() if v not in SEVERITIES]
    if bad:
        raise ValidationAppError(f"severity_map values must be in {SEVERITIES}")
    created = skipped = 0
    for _, row in gdf.iterrows():
        geoms, _ = _clean(row.geometry, polygonal=True)
        ht = str(row[type_field]).strip().lower() if type_field else hazard_type
        if not geoms or ht not in HAZARD_TYPES:
            skipped += 1
            continue
        sev = None
        if severity_field and row.get(severity_field) is not None:
            raw = str(row[severity_field]).strip()
            sev = severity_map.get(raw, raw.lower() if raw.lower() in SEVERITIES else None)
        db.add(HazardZone(project_id=project_id, hazard_type=ht, severity=sev,
                          area_m2=area_m2(geoms[0]), geom=from_shape(geoms[0], srid=4326),
                          dataset_version_id=version.id, origin="import",
                          is_demo=version.dataset.is_demo, created_by_id=user_id))
        created += 1
    return {"created": created, "skipped": skipped}


ENV_CATEGORIES = ("protected_area", "forest", "eco_restriction", "wetland", "water_body",
                  "sensitive_habitat", "coastal_regulation", "agriculture")


def load_environmental(db: Session, store: ObjectStore, version: DatasetVersion, project_id, *,
                       category: str | None, category_field: str | None,
                       category_map: dict[str, str] | None, name_field: str | None,
                       legal_status_field: str | None, user_id) -> dict[str, int]:
    gdf = _read_vector(store, version)
    cmap = {str(k): v for k, v in (category_map or {}).items()}
    bad = [v for v in [category, *cmap.values()] if v and v not in ENV_CATEGORIES]
    if bad:
        raise ValidationAppError(f"Unknown environmental categories {bad}",
                                 details={"categories": ENV_CATEGORIES})
    created, skipped = 0, defaultdict(int)
    for _, row in gdf.iterrows():
        geoms, _ = _clean(row.geometry, polygonal=True)
        cat = category
        if category_field:
            raw = str(row[category_field])
            cat = cmap.get(raw, raw if raw in ENV_CATEGORIES else None)
        if not geoms or cat is None:
            skipped["unmapped_category" if geoms else "no_polygon"] += 1
            continue
        db.add(EnvironmentalFeature(
            project_id=project_id, category=cat,
            name=str(row[name_field]) if name_field and row.get(name_field) is not None
            else None,
            legal_status=str(row[legal_status_field]) if legal_status_field and
            row.get(legal_status_field) is not None else None,
            source_reference=version.dataset.source_name, area_m2=area_m2(geoms[0]),
            geom=from_shape(geoms[0], srid=4326), dataset_version_id=version.id,
            origin="import", is_demo=version.dataset.is_demo, created_by_id=user_id))
        created += 1
    return {"created": created, "skipped": dict(skipped)}


def load_parcels(db: Session, store: ObjectStore, version: DatasetVersion, project: Project, *,
                 fields: dict[str, str], category_map: dict[str, str],
                 owner_fields: list[str], user_id) -> dict[str, Any]:
    """Load authorised cadastral parcels. Ownership comes from the record's own category
    through `category_map` (record text → government | private | community | forest |
    mixed); unmapped categories become "unknown"; a truthy dispute field makes it
    "disputed". Owner fields are kept in the restricted owner_details column."""
    from app.land.analysis import CATEGORIES, classify

    if version.dataset.kind != DataKind.CADASTRAL:
        raise ValidationAppError("Land parcels load from a cadastral dataset only")
    bad = [v for v in category_map.values() if v not in CATEGORIES or v == "disputed"]
    if bad:
        raise ValidationAppError(f"category_map values must be among {CATEGORIES[:-2]} "
                                 "(disputes come from the dispute field)")
    gdf = _read_vector(store, version)
    missing = [f for f in [*fields.values(), *owner_fields] if f and f not in gdf.columns]
    if missing:
        raise ValidationAppError(f"Fields not in data: {missing}",
                                 details={"fields": [c for c in gdf.columns if c != "geometry"]})

    def val(row, key):
        f = fields.get(key)
        v = row[f] if f else None
        return None if v is None or (isinstance(v, float) and v != v) else str(v)

    counts: dict[str, int] = defaultdict(int)
    unmapped: dict[str, int] = defaultdict(int)
    for _, row in gdf.iterrows():
        geoms, _ = _clean(row.geometry, polygonal=True)
        if not geoms:
            counts["skipped_no_polygon"] += 1
            continue
        raw = val(row, "ownership_category")
        dispute = val(row, "disputed")
        disputed = dispute is not None and dispute.strip().lower() in ("1", "true", "yes", "y")
        cat = classify(raw, disputed, category_map)
        if cat == "unknown" and raw:
            unmapped[raw] += 1
        counts[cat] += 1
        db.add(LandParcel(
            project_id=project.id, survey_number=val(row, "survey_number"),
            subdivision=val(row, "subdivision"), village=val(row, "village"),
            taluk=val(row, "taluk"), district=val(row, "district"),
            land_classification=val(row, "land_classification"),
            ownership_category_source=raw, record_reference=val(row, "record_reference"),
            ownership_type=cat, is_disputed=disputed, ownership_verified=False,
            owner_details={f: (None if row[f] is None else str(row[f])) for f in owner_fields},
            area_m2=area_m2(geoms[0], project.metric_crs_epsg),
            geom=from_shape(geoms[0], srid=4326), dataset_version_id=version.id,
            origin="import", is_demo=version.dataset.is_demo, created_by_id=user_id))
    return {"created": sum(v for k, v in counts.items() if not k.startswith("skipped")),
            "by_category": dict(counts), "unmapped_categories": dict(unmapped)}


def stored_path(store: ObjectStore, version: DatasetVersion) -> Path:
    if not version.storage_uri:
        raise ValidationAppError("This version has no stored file")
    return store.resolve(version.storage_uri)
