"""Authentication and authorization dependencies shared by all routers."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Path, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ForbiddenError, NotFoundError, UnauthorizedError
from app.core.permissions import OVERSIGHT_ROLES, Permission, has_permission
from app.core.security import TokenError, decode_access_token
from app.db.session import get_db
from app.models.auth import AuthSession, Membership, Organization, Role, User
from app.models.project import Project, ProjectMember

DB = Annotated[Session, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]


@dataclass
class AuthContext:
    user: User
    session_id: uuid.UUID
    org_roles: dict[uuid.UUID, Role] = field(default_factory=dict)

    def role_in(self, organization_id: uuid.UUID) -> Role | None:
        # Platform operators act as Administrator in every organization.
        if self.user.is_platform_admin:
            return Role.ADMINISTRATOR
        return self.org_roles.get(organization_id)


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise UnauthorizedError("Authentication required")
    return token


def get_auth(request: Request, db: DB, settings: Config) -> AuthContext:
    try:
        claims = decode_access_token(settings, _bearer(request))
        user_id, session_id = uuid.UUID(claims["sub"]), uuid.UUID(claims["sid"])
    except (TokenError, ValueError) as exc:
        raise UnauthorizedError("Invalid or expired access token") from exc

    user = db.get(User, user_id)
    session = db.get(AuthSession, session_id)
    now = datetime.now(UTC)
    if (
        user is None
        or not user.is_active
        or session is None
        or session.user_id != user.id
        or session.revoked_at is not None
        or session.expires_at <= now
    ):
        raise UnauthorizedError("Session is no longer valid")

    rows = db.execute(
        select(Membership.organization_id, Membership.role)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.user_id == user.id,
            Membership.is_active.is_(True),
            Organization.is_active.is_(True),
        )
    ).all()
    request.state.user = user
    return AuthContext(user=user, session_id=session_id, org_roles={o: r for o, r in rows})


Auth = Annotated[AuthContext, Depends(get_auth)]


def require_org_permission(permission: Permission) -> Callable[..., AuthContext]:
    """For routes with an `organization_id` path parameter."""

    def dep(auth: Auth, organization_id: Annotated[uuid.UUID, Path()]) -> AuthContext:
        role = auth.role_in(organization_id)
        if role is None:
            raise NotFoundError("Organization not found")
        if not has_permission(role, permission):
            raise ForbiddenError(f"Your role cannot perform '{permission.value}'")
        return auth

    return dep


def require_platform_admin(auth: Auth) -> AuthContext:
    if not auth.user.is_platform_admin:
        raise ForbiddenError("Platform administrator access required")
    return auth


# ---- project access ---------------------------------------------------------------


@dataclass
class ProjectContext:
    project: Project
    role: Role
    auth: AuthContext


def project_role(db: Session, auth: AuthContext, project: Project) -> Role | None:
    """The role a user holds in a project, or None when they have no access.

    Access is granted only to platform operators, Administrators/District Officers of the
    owning organization, and explicitly added project members who still hold an active
    membership in the owning organization. Everyone else gets no access, so deactivating
    a membership immediately removes access to all of that organization's projects.
    """
    org_role = auth.role_in(project.organization_id)
    if org_role is None:
        return None
    if org_role in OVERSIGHT_ROLES:
        return org_role
    return db.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project.id, ProjectMember.user_id == auth.user.id
        )
    )


def load_project(db: Session, auth: AuthContext, project_id: uuid.UUID,
                 permission: Permission) -> ProjectContext:
    project = db.get(Project, project_id)
    role = project_role(db, auth, project) if project else None
    if project is None or role is None:
        # Same response for "missing" and "not yours": project ids are not enumerable.
        raise NotFoundError("Project not found")
    if not has_permission(role, permission):
        raise ForbiddenError(f"Your project role cannot perform '{permission.value}'")
    return ProjectContext(project=project, role=role, auth=auth)


def require_project(permission: Permission) -> Callable[..., ProjectContext]:
    """For routes with a `project_id` path parameter."""

    def dep(db: DB, auth: Auth, project_id: Annotated[uuid.UUID, Path()]) -> ProjectContext:
        return load_project(db, auth, project_id, permission)

    return dep
