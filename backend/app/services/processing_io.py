"""Input lookup and output registration shared by processing handlers."""

import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationAppError
from app.ingest.storage import ObjectStore
from app.models.geo import Dataset, DatasetVersion
from app.models.project import Project
from app.services import ingest as ingest_svc


def input_version(db: Session, project: Project, version_id: Any, *,
                  kinds: tuple[str, ...] | None = None,
                  formats: tuple[str, ...] | None = None) -> DatasetVersion:
    """A dataset version usable by this project: its own data or shared reference data.
    Versions of other projects are reported as not found."""
    try:
        vid = uuid.UUID(str(version_id))
    except ValueError as exc:
        raise ValidationAppError("Invalid dataset version id") from exc
    v = db.get(DatasetVersion, vid)
    if v is None or v.dataset.project_id not in (None, project.id):
        raise NotFoundError("Dataset version not found")
    if kinds and v.dataset.kind not in kinds:
        raise ValidationAppError(f"Expected a {' or '.join(kinds)} dataset, got {v.dataset.kind}")
    if formats and v.file_format not in formats:
        raise ValidationAppError(f"Expected {' or '.join(formats)}, got {v.file_format}")
    if not v.storage_uri:
        raise ValidationAppError("This version has no stored file")
    return v


def version_ref(v: DatasetVersion) -> dict[str, Any]:
    return {"dataset_version_id": str(v.id), "dataset_id": str(v.dataset_id),
            "version": v.version, "checksum_sha256": v.checksum_sha256,
            "kind": v.dataset.kind, "processing_level": v.dataset.processing_level}


def gdal_path(store: ObjectStore, v: DatasetVersion) -> str:
    path = store.resolve(v.storage_uri)
    var = (v.metadata_ or {}).get("variable")
    if v.file_format == "netcdf" and var and (v.metadata_ or {}).get("variables"):
        return f"NETCDF:{path}:{var}"
    if v.file_format == "shp_zip":
        return f"/vsizip/{path}/{v.metadata_['shapefile']}"
    return str(path)


def derived_dataset(db: Session, project: Project, *, slug: str, name: str, kind: str,
                    level: str, source: Dataset | None, description: str | None = None,
                    user_id=None) -> Dataset:
    ds = db.scalar(select(Dataset).where(Dataset.project_id == project.id,
                                         Dataset.slug == slug))
    if ds is None:
        ds = Dataset(
            project_id=project.id, slug=slug[:120], name=name[:200], kind=kind,
            processing_level=level, description=description,
            source_name=source.source_name if source else "JALNIVA processing",
            source_url=source.source_url if source else None,
            license=source.license if source else None,
            attribution=source.attribution if source else None,
            is_demo=source.is_demo if source else False,
            is_restricted=source.is_restricted if source else False,
            created_by_id=user_id,
        )
        db.add(ds)
        db.flush()
    return ds


def register_output(db: Session, store: ObjectStore, ds: Dataset, path: Path, file_name: str,
                    *, method: str, user_id, provided: dict[str, Any], lineage: dict[str, Any],
                    metadata: dict[str, Any], flags: list[str] | None = None,
                    options: dict | None = None, max_bytes: int = 10 * 1024**3
                    ) -> tuple[DatasetVersion, bool]:
    obj = store.put_file(path, file_name, max_bytes, area="processed")
    return ingest_svc.create_version(
        db, store, ds, obj, method=method, user_id=user_id, provided=provided,
        options=options, extra_metadata=metadata, extra_flags=flags, extra_lineage=lineage)
