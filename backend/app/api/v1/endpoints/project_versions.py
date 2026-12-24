import hashlib
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, ProjectContext, require_project
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.models.geo import ProjectVersion
from app.services import audit
from app.services import project_versions as pv

router = APIRouter(prefix="/projects/{project_id}/versions", tags=["project versions"])

ReadProject = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Versioner = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_VERSION))]


class VersionIn(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=5000)


def _summary(v: ProjectVersion) -> dict:
    return {"id": str(v.id), "version": v.version, "label": v.label, "notes": v.notes,
            "checksum_sha256": v.checksum_sha256, "counts": v.snapshot.get("counts", {}),
            "created_by_id": str(v.created_by_id) if v.created_by_id else None,
            "created_at": v.created_at.isoformat()}


def _get(db, project_id: uuid.UUID, number: int) -> ProjectVersion:
    v = db.scalar(select(ProjectVersion).where(ProjectVersion.project_id == project_id,
                                               ProjectVersion.version == number))
    if v is None:
        raise NotFoundError(f"Version {number} not found")
    return v


@router.post("", status_code=status.HTTP_201_CREATED)
def create_version(body: VersionIn, request: Request, ctx: Versioner, db: DB):
    v = pv.create_version(db, ctx.project, label=body.label, notes=body.notes,
                          user_id=ctx.auth.user.id)
    audit.record(db, "project.version_create", actor=ctx.auth.user, request=request,
                 entity_type="project_version", entity_id=v.id,
                 organization_id=ctx.project.organization_id, project_id=ctx.project.id,
                 details={"version": v.version, "checksum": v.checksum_sha256})
    db.commit()
    return _summary(v)


@router.get("")
def list_versions(ctx: ReadProject, db: DB):
    rows = db.scalars(select(ProjectVersion).where(ProjectVersion.project_id == ctx.project.id)
                      .order_by(ProjectVersion.version.desc()))
    return [_summary(v) for v in rows]


@router.get("/{number}")
def get_version(number: int, ctx: ReadProject, db: DB):
    v = _get(db, ctx.project.id, number)
    intact = hashlib.sha256(pv.canonical(v.snapshot)).hexdigest() == v.checksum_sha256
    return {**_summary(v), "checksum_verified": intact, "snapshot": v.snapshot}


@router.get("/{number}/diff/{other}")
def diff_versions(number: int, other: int, ctx: ReadProject, db: DB):
    """Feature ids added/removed/changed going from version `number` to `other`."""
    a, b = _get(db, ctx.project.id, number), _get(db, ctx.project.id, other)
    return {"from": number, "to": other, "layers": pv.diff(a.snapshot, b.snapshot)}
