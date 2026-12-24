import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.api.deps import DB, Auth, load_project
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission, has_permission
from app.models.auth import AuditLog
from app.schemas.auth import AuditLogOut

router = APIRouter(prefix="/audit-logs", tags=["audit"])


@router.get("", response_model=list[AuditLogOut])
def list_audit_logs(
    auth: Auth,
    db: DB,
    organization_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    action: str | None = Query(default=None, max_length=80),
    actor_user_id: uuid.UUID | None = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    """Newest first. Scope by organization or project; page with `before`."""
    q = select(AuditLog)
    if project_id is not None:
        ctx = load_project(db, auth, project_id, Permission.AUDIT_READ)
        q = q.where(AuditLog.project_id == ctx.project.id)
    elif organization_id is not None:
        role = auth.role_in(organization_id)
        if role is None:
            raise NotFoundError("Organization not found")
        if not has_permission(role, Permission.AUDIT_READ):
            raise ForbiddenError("Your role cannot read audit logs")
        q = q.where(AuditLog.organization_id == organization_id)
    elif not auth.user.is_platform_admin:
        raise ValidationAppError("organization_id or project_id is required")

    if action:
        q = q.where(AuditLog.action == action)
    if actor_user_id:
        q = q.where(AuditLog.actor_user_id == actor_user_id)
    if before:
        q = q.where(AuditLog.occurred_at < before)
    return db.scalars(q.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc()).limit(limit))
