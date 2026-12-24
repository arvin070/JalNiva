import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.auth import Role


class ProjectIn(BaseModel):
    organization_id: uuid.UUID
    code: str = Field(min_length=2, max_length=40, pattern=r"^[A-Z0-9][A-Z0-9_-]*$")
    name: str = Field(min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    district: str | None = Field(default="Kanniyakumari", max_length=100)
    state: str | None = Field(default="Tamil Nadu", max_length=100)
    # M03: optional GeoJSON Polygon/MultiPolygon in EPSG:4326.
    study_area: dict[str, Any] | None = None
    metric_crs_epsg: int | None = None


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    status: Literal["active", "on_hold", "archived"] | None = None
    study_area: dict[str, Any] | None = None
    metric_crs_epsg: int | None = None


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    code: str
    name: str
    description: str | None
    status: str
    district: str | None
    state: str | None
    metric_crs_epsg: int
    study_area: dict[str, Any] | None = None
    created_at: datetime
    my_role: Role | None = None


class ProjectMemberIn(BaseModel):
    user_id: uuid.UUID
    role: Role


class ProjectMemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str
    role: Role
    added_at: datetime
