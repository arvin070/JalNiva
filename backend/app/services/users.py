from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import ROLE_LABELS, ROLE_PERMISSIONS
from app.models.auth import Membership, Organization, Role, User
from app.schemas.auth import MembershipOut, MeOut, UserOut


def me_view(db: Session, user: User) -> MeOut:
    rows = db.execute(
        select(Membership, Organization)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.user_id == user.id,
            Membership.is_active.is_(True),
            Organization.is_active.is_(True),
        )
        .order_by(Organization.name)
    ).all()
    memberships = [
        MembershipOut(
            organization_id=org.id,
            organization_name=org.name,
            role=m.role,
            role_label=ROLE_LABELS[m.role],
            permissions=sorted(p.value for p in ROLE_PERMISSIONS[m.role]),
        )
        for m, org in rows
    ]
    return MeOut(**UserOut.model_validate(user).model_dump(), memberships=memberships)


def active_admin_count(db: Session, organization_id) -> int:
    return len(db.scalars(
        select(Membership.id).where(
            Membership.organization_id == organization_id,
            Membership.role == Role.ADMINISTRATOR,
            Membership.is_active.is_(True),
        )
    ).all())
