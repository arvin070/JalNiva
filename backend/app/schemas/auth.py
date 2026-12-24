import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.auth import Role


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class LoginIn(BaseModel):
    # Not EmailStr: login only looks the address up, and must not reveal policy details.
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class RegisterIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    full_name: str = Field(min_length=2, max_length=200)
    password: str = Field(min_length=1, max_length=256)


class AcceptInvitationIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class MembershipOut(ORM):
    organization_id: uuid.UUID
    organization_name: str
    role: Role
    role_label: str
    permissions: list[str]


class UserOut(ORM):
    id: uuid.UUID
    email: str
    full_name: str
    phone: str | None
    designation: str | None
    department: str | None
    is_active: bool
    is_platform_admin: bool
    last_login_at: datetime | None
    created_at: datetime


class MeOut(UserOut):
    memberships: list[MembershipOut]


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: MeOut


class ProfileUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    phone: str | None = Field(default=None, max_length=30)
    designation: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=200)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class SessionOut(ORM):
    id: uuid.UUID
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    user_agent: str | None
    ip_address: Any | None
    current: bool = False


class InvitationPreview(BaseModel):
    organization_name: str
    email: str
    role: Role
    role_label: str
    expires_at: datetime


class OrganizationIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    slug: str = Field(min_length=2, max_length=80, pattern=r"^[a-z0-9-]+$")
    kind: str = Field(default="government_department", max_length=50)
    district: str | None = Field(default="Kanniyakumari", max_length=100)


class OrganizationOut(ORM):
    id: uuid.UUID
    name: str
    slug: str
    kind: str
    district: str | None
    is_active: bool
    created_at: datetime


class InvitationIn(BaseModel):
    email: EmailStr
    role: Role


class InvitationOut(ORM):
    id: uuid.UUID
    organization_id: uuid.UUID
    email: str
    role: Role
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None


class InvitationCreated(InvitationOut):
    token: str = Field(description="Shown once. Share it through an official channel.")
    register_path: str


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str
    designation: str | None
    role: Role
    is_active: bool
    joined_at: datetime


class MemberUpdate(BaseModel):
    role: Role | None = None
    is_active: bool | None = None


class AuditLogOut(ORM):
    id: int
    occurred_at: datetime
    actor_user_id: uuid.UUID | None
    actor_email: str | None
    action: str
    outcome: str
    entity_type: str | None
    entity_id: str | None
    organization_id: uuid.UUID | None
    project_id: uuid.UUID | None
    ip_address: Any | None
    request_id: str | None
    details: dict
