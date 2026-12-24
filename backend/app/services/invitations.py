"""Invitation-only registration.

An Administrator (any role) or District Officer (field roles only) invites an email into
their organization. The raw token is returned once to the inviter, who passes it on
through an official channel; only its hash is stored.
"""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import ROLE_LABELS, can_grant
from app.core.security import hash_password, hash_token, new_opaque_token, password_problems
from app.models.auth import Invitation, Membership, Role, User
from app.services import audit
from app.services.auth import normalise_email


def _now() -> datetime:
    return datetime.now(UTC)


def create_invitation(
    db: Session,
    settings: Settings,
    *,
    inviter: User,
    inviter_role: Role,
    organization_id: uuid.UUID,
    email: str,
    role: Role,
    request: Request | None,
) -> tuple[Invitation, str]:
    email = normalise_email(email)
    if not can_grant(inviter_role, role):
        raise ForbiddenError(
            f"{ROLE_LABELS[inviter_role]} cannot invite a {ROLE_LABELS[role]}"
        )
    existing = db.scalar(
        select(Membership).join(User, User.id == Membership.user_id)
        .where(User.email == email, Membership.organization_id == organization_id)
    )
    if existing:
        raise ConflictError("This person is already a member of the organization")

    # A new invitation replaces any pending one for the same email and organization.
    for pending in db.scalars(
        select(Invitation).where(
            Invitation.email == email,
            Invitation.organization_id == organization_id,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
        )
    ):
        pending.revoked_at = _now()

    raw = new_opaque_token()
    inv = Invitation(
        organization_id=organization_id,
        email=email,
        role=role,
        token_hash=hash_token(raw),
        invited_by_id=inviter.id,
        expires_at=_now() + timedelta(hours=settings.invitation_ttl_hours),
    )
    db.add(inv)
    db.flush()
    audit.record(db, "invitation.create", actor=inviter, request=request,
                 entity_type="invitation", entity_id=inv.id, organization_id=organization_id,
                 details={"email": email, "role": role.value})
    return inv, raw


def get_valid_invitation(db: Session, raw_token: str) -> Invitation:
    inv = db.scalar(select(Invitation).where(Invitation.token_hash == hash_token(raw_token)))
    if (
        inv is None
        or inv.accepted_at is not None
        or inv.revoked_at is not None
        or inv.expires_at <= _now()
        or not inv.organization.is_active
    ):
        raise NotFoundError("Invitation is invalid, expired or already used")
    return inv


def _join(db: Session, inv: Invitation, user: User) -> Membership:
    membership = Membership(
        user_id=user.id, organization_id=inv.organization_id, role=inv.role,
        invited_by_id=inv.invited_by_id,
    )
    db.add(membership)
    inv.accepted_at = _now()
    inv.accepted_by_id = user.id
    return membership


def register_with_invitation(
    db: Session, *, raw_token: str, full_name: str, password: str, request: Request | None
) -> User:
    inv = get_valid_invitation(db, raw_token)
    if db.scalar(select(User.id).where(User.email == inv.email)):
        raise ConflictError(
            "An account with this email exists; sign in and accept the invitation instead"
        )
    problems = password_problems(password, inv.email)
    if problems:
        raise ValidationAppError("Password does not meet the policy", details=problems)

    user = User(email=inv.email, full_name=full_name.strip(), password_hash=hash_password(password))
    db.add(user)
    db.flush()
    _join(db, inv, user)
    audit.record(db, "auth.register", actor=user, request=request, entity_type="user",
                 entity_id=user.id, organization_id=inv.organization_id,
                 details={"invitation_id": str(inv.id), "role": inv.role.value})
    return user


def accept_as_existing_user(
    db: Session, *, user: User, raw_token: str, request: Request | None
) -> Membership:
    inv = get_valid_invitation(db, raw_token)
    if inv.email != user.email:
        raise ForbiddenError("This invitation was issued to a different email address")
    if db.scalar(select(Membership.id).where(
        Membership.user_id == user.id, Membership.organization_id == inv.organization_id
    )):
        raise ConflictError("You are already a member of this organization")
    membership = _join(db, inv, user)
    audit.record(db, "invitation.accept", actor=user, request=request, entity_type="invitation",
                 entity_id=inv.id, organization_id=inv.organization_id,
                 details={"role": inv.role.value})
    return membership
