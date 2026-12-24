import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select

from app.api.deps import DB, AuthContext, Config, require_org_permission, require_platform_admin
from app.api.deps import Auth as AuthDep
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.core.permissions import Permission, can_grant
from app.models.auth import Invitation, Membership, Organization, Role, User
from app.models.base import utcnow
from app.schemas.auth import (
    InvitationCreated,
    InvitationIn,
    InvitationOut,
    MemberOut,
    MemberUpdate,
    OrganizationIn,
    OrganizationOut,
)
from app.services import audit
from app.services.auth import revoke_all_sessions
from app.services.invitations import create_invitation
from app.services.users import active_admin_count

router = APIRouter(prefix="/organizations", tags=["organizations"])

PlatformAdmin = Annotated[AuthContext, Depends(require_platform_admin)]
CanInvite = Annotated[AuthContext, Depends(require_org_permission(Permission.USERS_INVITE))]
CanManage = Annotated[AuthContext, Depends(require_org_permission(Permission.USERS_MANAGE))]
Member = Annotated[AuthContext, Depends(require_org_permission(Permission.PROJECT_READ))]


@router.post("", response_model=OrganizationOut, status_code=status.HTTP_201_CREATED)
def create_organization(body: OrganizationIn, request: Request, auth: PlatformAdmin, db: DB):
    if db.scalar(select(Organization.id).where(Organization.slug == body.slug)):
        raise ConflictError("An organization with this slug already exists")
    org = Organization(**body.model_dump())
    db.add(org)
    db.flush()
    audit.record(db, "organization.create", actor=auth.user, request=request,
                 entity_type="organization", entity_id=org.id, organization_id=org.id)
    db.commit()
    return org


@router.get("", response_model=list[OrganizationOut])
def list_organizations(auth: AuthDep, db: DB):
    q = select(Organization).order_by(Organization.name)
    if not auth.user.is_platform_admin:
        q = q.where(Organization.id.in_(auth.org_roles.keys()))
    return db.scalars(q).all()


@router.get("/{organization_id}", response_model=OrganizationOut)
def get_organization(organization_id: uuid.UUID, auth: Member, db: DB):
    org = db.get(Organization, organization_id)
    if org is None:
        raise NotFoundError("Organization not found")
    return org


@router.get("/{organization_id}/members", response_model=list[MemberOut])
def list_members(organization_id: uuid.UUID, auth: CanInvite, db: DB):
    rows = db.execute(
        select(Membership, User).join(User, User.id == Membership.user_id)
        .where(Membership.organization_id == organization_id).order_by(User.full_name)
    ).all()
    return [
        MemberOut(user_id=u.id, email=u.email, full_name=u.full_name, designation=u.designation,
                  role=m.role, is_active=m.is_active and u.is_active, joined_at=m.created_at)
        for m, u in rows
    ]


@router.patch("/{organization_id}/members/{user_id}", response_model=MemberOut)
def update_member(organization_id: uuid.UUID, user_id: uuid.UUID, body: MemberUpdate,
                  request: Request, auth: CanManage, db: DB):
    m = db.scalar(select(Membership).where(
        Membership.organization_id == organization_id, Membership.user_id == user_id
    ))
    if m is None:
        raise NotFoundError("Member not found")
    granter = auth.role_in(organization_id)
    if body.role is not None and not can_grant(granter, body.role):
        raise ForbiddenError("You cannot grant this role")

    losing_admin = m.role == Role.ADMINISTRATOR and m.is_active and (
        (body.role is not None and body.role != Role.ADMINISTRATOR) or body.is_active is False
    )
    if losing_admin and active_admin_count(db, organization_id) <= 1:
        raise ConflictError("An organization must keep at least one active Administrator")

    before = {"role": m.role.value, "is_active": m.is_active}
    if body.role is not None:
        m.role = body.role
    if body.is_active is not None:
        m.is_active = body.is_active
    if body.is_active is False:
        # Sessions are per user; ending them forces a fresh login with the new rights.
        revoke_all_sessions(db, user_id, "membership_deactivated")
    audit.record(db, "membership.update", actor=auth.user, request=request,
                 entity_type="user", entity_id=user_id, organization_id=organization_id,
                 details={"before": before, "after": {"role": m.role.value,
                                                      "is_active": m.is_active}})
    db.commit()
    u = db.get(User, user_id)
    return MemberOut(user_id=u.id, email=u.email, full_name=u.full_name,
                     designation=u.designation, role=m.role, is_active=m.is_active,
                     joined_at=m.created_at)


@router.post("/{organization_id}/invitations", response_model=InvitationCreated,
             status_code=status.HTTP_201_CREATED)
def invite(organization_id: uuid.UUID, body: InvitationIn, request: Request, auth: CanInvite,
           db: DB, settings: Config):
    inv, token = create_invitation(
        db, settings, inviter=auth.user, inviter_role=auth.role_in(organization_id),
        organization_id=organization_id, email=body.email, role=body.role, request=request,
    )
    db.commit()
    return InvitationCreated(**InvitationOut.model_validate(inv).model_dump(), token=token,
                             register_path=f"/register?token={token}")


@router.get("/{organization_id}/invitations", response_model=list[InvitationOut])
def list_invitations(organization_id: uuid.UUID, auth: CanInvite, db: DB):
    return db.scalars(
        select(Invitation).where(Invitation.organization_id == organization_id)
        .order_by(Invitation.created_at.desc()).limit(200)
    ).all()


@router.delete("/{organization_id}/invitations/{invitation_id}",
               status_code=status.HTTP_204_NO_CONTENT)
def revoke_invitation(organization_id: uuid.UUID, invitation_id: uuid.UUID, request: Request,
                      auth: CanInvite, db: DB):
    inv = db.get(Invitation, invitation_id)
    if inv is None or inv.organization_id != organization_id:
        raise NotFoundError("Invitation not found")
    if inv.accepted_at is None and inv.revoked_at is None:
        inv.revoked_at = utcnow()
        audit.record(db, "invitation.revoke", actor=auth.user, request=request,
                     entity_type="invitation", entity_id=inv.id,
                     organization_id=organization_id)
        db.commit()
