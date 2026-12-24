"""Projects and project membership. All access goes through app.api.deps.load_project."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import or_, select

from app.api.deps import DB, Auth, ProjectContext, project_role, require_project
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import OVERSIGHT_ROLES, Permission, can_grant, has_permission
from app.geo.crs import utm_epsg_for, validate_metric_epsg
from app.geo.geometry import parse_geometry, to_db, to_geojson
from app.models.auth import Membership, User
from app.models.project import Project, ProjectMember
from app.schemas.project import (
    ProjectIn,
    ProjectMemberIn,
    ProjectMemberOut,
    ProjectOut,
    ProjectUpdate,
)
from app.services import audit

router = APIRouter(prefix="/projects", tags=["projects"])

ReadProject = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
UpdateProject = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_UPDATE))]
ManageMembers = Annotated[
    ProjectContext, Depends(require_project(Permission.PROJECT_MANAGE_MEMBERS))
]


def project_out(project: Project, role=None) -> ProjectOut:
    # The ORM holds the study area as a database geometry; convert it before validation
    # (validating the raw geometry against the GeoJSON dict field fails).
    data = {f: getattr(project, f) for f in ProjectOut.model_fields
            if f not in ("study_area", "my_role") and hasattr(project, f)}
    return ProjectOut.model_validate({**data, "study_area": to_geojson(project.study_area),
                                      "my_role": role})


def _apply_study_area(project: Project, geojson: dict | None, epsg: int | None) -> None:
    if geojson is not None:
        geom = parse_geometry(geojson, expected="MultiPolygon")
        project.study_area = to_db(geom)
        if epsg is None:
            c = geom.centroid
            epsg = utm_epsg_for(c.x, c.y)
    if epsg is not None:
        project.metric_crs_epsg = validate_metric_epsg(epsg)


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
def create_project(body: ProjectIn, request: Request, auth: Auth, db: DB):
    role = auth.role_in(body.organization_id)
    if role is None:
        raise NotFoundError("Organization not found")
    if not has_permission(role, Permission.PROJECT_CREATE):
        raise ForbiddenError("Your role cannot create projects")
    if db.scalar(select(Project.id).where(Project.code == body.code)):
        raise ConflictError(f"Project code {body.code} is already used")

    project = Project(
        organization_id=body.organization_id, code=body.code, name=body.name,
        description=body.description, district=body.district, state=body.state,
        created_by_id=auth.user.id,
    )
    _apply_study_area(project, body.study_area, body.metric_crs_epsg)
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=auth.user.id, role=role,
                         added_by_id=auth.user.id))
    audit.record(db, "project.create", actor=auth.user, request=request, entity_type="project",
                 entity_id=project.id, organization_id=project.organization_id,
                 project_id=project.id, details={"code": project.code})
    db.commit()
    return project_out(project, role)


@router.get("", response_model=list[ProjectOut])
def list_projects(auth: Auth, db: DB):
    """Only projects the caller can open: oversight orgs' projects plus memberships."""
    q = select(Project).order_by(Project.created_at.desc())
    if not auth.user.is_platform_admin:
        oversight = [o for o, r in auth.org_roles.items() if r in OVERSIGHT_ROLES]
        member_of = (
            select(ProjectMember.project_id).where(ProjectMember.user_id == auth.user.id)
        )
        q = q.where(
            Project.organization_id.in_(list(auth.org_roles)),
            or_(Project.organization_id.in_(oversight), Project.id.in_(member_of)),
        )
    return [project_out(p, project_role(db, auth, p)) for p in db.scalars(q)]


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(ctx: ReadProject):
    return project_out(ctx.project, ctx.role)


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(body: ProjectUpdate, request: Request, ctx: UpdateProject, db: DB):
    p = ctx.project
    changes = body.model_dump(exclude_unset=True)
    for key in ("name", "description", "status"):
        if key in changes:
            if changes[key] is None and key != "description":
                raise ValidationAppError(f"{key} cannot be null")
            setattr(p, key, changes[key])
    if "study_area" in changes or "metric_crs_epsg" in changes:
        _apply_study_area(p, changes.get("study_area"), changes.get("metric_crs_epsg"))
    audit.record(db, "project.update", actor=ctx.auth.user, request=request,
                 entity_type="project", entity_id=p.id, organization_id=p.organization_id,
                 project_id=p.id, details={"fields": sorted(changes)})
    db.commit()
    return project_out(p, ctx.role)


@router.get("/{project_id}/members", response_model=list[ProjectMemberOut])
def list_project_members(ctx: ReadProject, db: DB):
    rows = db.execute(
        select(ProjectMember, User).join(User, User.id == ProjectMember.user_id)
        .where(ProjectMember.project_id == ctx.project.id).order_by(User.full_name)
    ).all()
    return [ProjectMemberOut(user_id=u.id, email=u.email, full_name=u.full_name, role=m.role,
                             added_at=m.created_at) for m, u in rows]


@router.post("/{project_id}/members", response_model=ProjectMemberOut,
             status_code=status.HTTP_201_CREATED)
def add_project_member(body: ProjectMemberIn, request: Request, ctx: ManageMembers, db: DB):
    p = ctx.project
    if not can_grant(ctx.role, body.role):
        raise ForbiddenError("You cannot assign this project role")
    # Members must belong to the owning organization: no cross-organization leakage.
    user = db.get(User, body.user_id)
    in_org = db.scalar(select(Membership.id).where(
        Membership.user_id == body.user_id, Membership.organization_id == p.organization_id,
        Membership.is_active.is_(True),
    ))
    if user is None or not user.is_active or in_org is None:
        raise NotFoundError("User is not an active member of this project's organization")

    member = db.scalar(select(ProjectMember).where(
        ProjectMember.project_id == p.id, ProjectMember.user_id == body.user_id
    ))
    action = "project.member_update" if member else "project.member_add"
    if member:
        member.role = body.role
    else:
        member = ProjectMember(project_id=p.id, user_id=body.user_id, role=body.role,
                               added_by_id=ctx.auth.user.id)
        db.add(member)
    audit.record(db, action, actor=ctx.auth.user, request=request, entity_type="user",
                 entity_id=body.user_id, organization_id=p.organization_id, project_id=p.id,
                 details={"role": body.role.value})
    db.commit()
    return ProjectMemberOut(user_id=user.id, email=user.email, full_name=user.full_name,
                            role=member.role, added_at=member.created_at)


@router.delete("/{project_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_project_member(user_id: uuid.UUID, request: Request, ctx: ManageMembers, db: DB):
    member = db.scalar(select(ProjectMember).where(
        ProjectMember.project_id == ctx.project.id, ProjectMember.user_id == user_id
    ))
    if member is None:
        raise NotFoundError("Project member not found")
    if not can_grant(ctx.role, member.role):
        raise ForbiddenError("You cannot remove a member with this role")
    db.delete(member)
    audit.record(db, "project.member_remove", actor=ctx.auth.user, request=request,
                 entity_type="user", entity_id=user_id,
                 organization_id=ctx.project.organization_id, project_id=ctx.project.id)
    db.commit()
