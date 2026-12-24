"""Dataset visibility rules and serialisation (shared by M03 catalogue and M04 imports)."""

import uuid
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import Select, inspect, or_, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, load_project, project_role
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.permissions import Permission, has_permission
from app.geo.geometry import to_geojson
from app.models.geo import Dataset, DatasetVersion
from app.models.project import Project


def can_read(db: Session, auth: AuthContext, ds: Dataset) -> bool:
    if ds.project_id is None:
        # Shared reference data: open to every signed-in user unless restricted.
        return not ds.is_restricted or auth.user.is_platform_admin
    project = db.get(Project, ds.project_id)
    role = project_role(db, auth, project) if project else None
    needed = Permission.DATASET_READ_RESTRICTED if ds.is_restricted else Permission.DATASET_READ
    return has_permission(role, needed)


def get_readable(db: Session, auth: AuthContext, dataset_id: uuid.UUID) -> Dataset:
    ds = db.get(Dataset, dataset_id)
    if ds is None or not can_read(db, auth, ds):
        raise NotFoundError("Dataset not found")
    return ds


def get_importable(db: Session, auth: AuthContext, dataset_id: uuid.UUID) -> Dataset:
    """Dataset the caller may add versions to."""
    ds = get_readable(db, auth, dataset_id)
    if ds.project_id is None:
        if not auth.user.is_platform_admin:
            raise ForbiddenError("Only platform administrators update shared reference data")
    else:
        load_project(db, auth, ds.project_id, Permission.DATASET_IMPORT)
    return ds


def visible_query(db: Session, auth: AuthContext, project_id: uuid.UUID | None,
                  include_shared: bool) -> Select:
    clauses = []
    if project_id is not None:
        ctx = load_project(db, auth, project_id, Permission.DATASET_READ)
        if has_permission(ctx.role, Permission.DATASET_READ_RESTRICTED):
            clauses.append(Dataset.project_id == project_id)
        else:
            clauses.append((Dataset.project_id == project_id) & ~Dataset.is_restricted)
    if include_shared or project_id is None:
        shared = Dataset.project_id.is_(None)
        if not auth.user.is_platform_admin:
            shared = shared & ~Dataset.is_restricted
        clauses.append(shared)
    return select(Dataset).where(or_(*clauses))


def _attrs(obj: Any) -> dict[str, Any]:
    # Mapper attribute names (e.g. `metadata_`), not column names: `metadata` on a model
    # is SQLAlchemy's MetaData object.
    return {a.key: getattr(obj, a.key) for a in inspect(obj).mapper.column_attrs}


def version_out(v: DatasetVersion) -> dict[str, Any]:
    data = _attrs(v)
    data["metadata"] = data.pop("metadata_")
    data.pop("storage_uri")  # internal path; files are served through the API
    data["footprint"] = to_geojson(v.footprint)
    return jsonable_encoder(data)


def dataset_out(ds: Dataset, with_versions: bool = False) -> dict[str, Any]:
    data = _attrs(ds)
    latest = ds.versions[-1] if ds.versions else None
    data["latest_version"] = version_out(latest) if latest else None
    data["version_count"] = len(ds.versions)
    if with_versions:
        data["versions"] = [version_out(v) for v in ds.versions]
    return jsonable_encoder(data)
