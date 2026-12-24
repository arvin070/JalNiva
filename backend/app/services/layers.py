"""Registry of project-scoped GeoJSON layers and their read/write rules.

Each layer maps a URL name to an ORM model, its geometry type, the permission needed to
write it, a strict Pydantic schema for feature properties, and the metric to compute.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from fastapi.encoders import jsonable_encoder
from geoalchemy2 import Geometry
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.geo.crs import area_m2, length_m
from app.geo.geometry import parse_geometry, to_db, to_geojson
from app.models.geo import (
    CandidateSite,
    DatasetVersion,
    DrainageLine,
    HazardZone,
    LandParcel,
    Structure,
    Survey,
    TerrainProduct,
    Watershed,
)
from app.models.project import Project

Origin = Literal["import", "manual", "model", "survey"]


class BaseProps(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: Origin = "manual"
    confidence: float | None = Field(default=None, ge=0, le=1)
    is_demo: bool = False
    notes: str | None = Field(default=None, max_length=5000)
    dataset_version_id: uuid.UUID | None = None


class WatershedProps(BaseProps):
    name: str = Field(min_length=1, max_length=200)
    code: str | None = Field(default=None, max_length=40)
    level: str | None = Field(default=None, max_length=30)
    parent_id: uuid.UUID | None = None
    outlet: dict[str, Any] | None = None


class DrainageProps(BaseProps):
    name: str | None = Field(default=None, max_length=200)
    watershed_id: uuid.UUID | None = None
    stream_order: int | None = Field(default=None, ge=1, le=15)
    flow_type: Literal["perennial", "intermittent", "ephemeral"] | None = None


OWNERSHIP = Literal["government", "private", "community", "temple", "forest", "disputed",
                    "mixed", "unknown"]


class ParcelProps(BaseProps):
    survey_number: str | None = Field(default=None, max_length=60)
    village: str | None = Field(default=None, max_length=120)
    land_use: str | None = Field(default=None, max_length=60)
    ownership_type: OWNERSHIP = "unknown"
    ownership_verified: bool = False
    verification_source: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _verified_needs_source(self) -> "ParcelProps":
        if self.ownership_verified and not self.verification_source:
            raise ValueError("ownership_verified requires verification_source (the record "
                             "the ownership was checked against)")
        return self


class HazardProps(BaseProps):
    hazard_type: Literal["flood", "landslide", "coastal_erosion", "storm_surge",
                         "salinity_intrusion", "drought", "other"]
    severity: Literal["low", "moderate", "high", "very_high"] | None = None
    return_period_years: float | None = Field(default=None, gt=0)


STRUCTURE_TYPES = Literal["check_dam", "percolation_pond", "percolation_tank", "farm_pond",
                          "recharge_structure", "recharge_shaft",
                          "recharge_well", "nala_bund", "gabion", "contour_trench",
                          "subsurface_dyke", "tank_rehabilitation", "other"]


class SiteProps(BaseProps):
    name: str | None = Field(default=None, max_length=200)
    structure_type: STRUCTURE_TYPES
    status: Literal["proposed", "screened", "shortlisted", "rejected"] = "proposed"
    watershed_id: uuid.UUID | None = None
    suitability_score: float | None = Field(default=None, ge=0, le=100)
    rationale: dict[str, Any] = Field(default_factory=dict)
    elevation_m: float | None = None


class StructureProps(BaseProps):
    name: str | None = Field(default=None, max_length=200)
    structure_type: STRUCTURE_TYPES
    lifecycle: Literal["existing", "planned", "under_construction", "completed",
                       "decommissioned"] = "planned"
    candidate_site_id: uuid.UUID | None = None
    capacity_m3: float | None = Field(default=None, ge=0)
    design: dict[str, Any] = Field(default_factory=dict)
    footprint: dict[str, Any] | None = None
    alignment: dict[str, Any] | None = None


class SurveyProps(BaseProps):
    origin: Origin = "survey"
    candidate_site_id: uuid.UUID | None = None
    structure_id: uuid.UUID | None = None
    surveyed_at: datetime | None = None
    gps_accuracy_m: float | None = Field(default=None, ge=0)
    observations: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class LayerSpec:
    name: str
    model: type
    geom_type: str
    write: Permission | None
    props: type[BaseProps] | None
    metric: Literal["area", "length"] | None = None
    # Extra geometry columns carried in properties: column -> geometry type.
    extra_geoms: tuple[tuple[str, str], ...] = ()
    geom_attr: str = "geom"
    shared_reference: bool = False  # rows with project_id NULL are visible to every project


LAYERS: dict[str, LayerSpec] = {
    s.name: s
    for s in (
        LayerSpec("watersheds", Watershed, "MultiPolygon", Permission.GEODATA_WRITE,
                  WatershedProps, "area", (("outlet", "Point"),)),
        LayerSpec("drainage-lines", DrainageLine, "LineString", Permission.GEODATA_WRITE,
                  DrainageProps, "length"),
        LayerSpec("land-parcels", LandParcel, "MultiPolygon", Permission.GEODATA_WRITE,
                  ParcelProps, "area"),
        LayerSpec("hazard-zones", HazardZone, "MultiPolygon", Permission.GEODATA_WRITE,
                  HazardProps, "area", shared_reference=True),
        LayerSpec("candidate-sites", CandidateSite, "Point", Permission.SITE_WRITE, SiteProps),
        LayerSpec("structures", Structure, "Point", Permission.STRUCTURE_WRITE, StructureProps,
                  extra_geoms=(("footprint", "Polygon"), ("alignment", "LineString"))),
        LayerSpec("surveys", Survey, "Point", Permission.SURVEY_SUBMIT, SurveyProps),
        # Produced by processing modules; read-only here.
        LayerSpec("terrain-products", TerrainProduct, "Polygon", None, None,
                  geom_attr="footprint"),
    )
}

# Foreign keys in properties that must point at rows of the same project.
_SAME_PROJECT_REFS = {
    "watershed_id": Watershed,
    "parent_id": Watershed,
    "candidate_site_id": CandidateSite,
    "structure_id": Structure,
}

# owner_details holds personal data: never exposed through the generic layer API.
_HIDDEN = {"project_id", "owner_details"}


def get_layer(name: str) -> LayerSpec:
    spec = LAYERS.get(name)
    if spec is None:
        raise NotFoundError(f"Unknown layer '{name}'", details={"layers": sorted(LAYERS)})
    return spec


def to_feature(spec: LayerSpec, row: Any, extra: dict[str, Any] | None = None) -> dict:
    props: dict[str, Any] = {}
    for col in row.__table__.columns:
        if col.key in _HIDDEN or col.key == spec.geom_attr:
            continue
        value = getattr(row, col.key)
        props[col.key] = to_geojson(value) if isinstance(col.type, Geometry) else value
    if extra:
        props.update(extra)
    return {
        "type": "Feature",
        "id": str(row.id),
        "geometry": to_geojson(getattr(row, spec.geom_attr)),
        "properties": jsonable_encoder(props),
    }


def feature_collection(features: list[dict], **meta: Any) -> dict:
    return {"type": "FeatureCollection", "features": features, **meta}


def _check_refs(db: Session, project: Project, values: dict[str, Any]) -> None:
    for key, model in _SAME_PROJECT_REFS.items():
        ref = values.get(key)
        if ref is not None:
            target = db.get(model, ref)
            if target is None or target.project_id != project.id:
                raise ValidationAppError(f"{key} does not refer to a feature in this project")
    dv = values.get("dataset_version_id")
    if dv is not None:
        version = db.get(DatasetVersion, dv)
        if version is None or version.dataset.project_id not in (None, project.id):
            raise ValidationAppError("dataset_version_id is not available to this project")


def apply_feature(
    db: Session, spec: LayerSpec, project: Project, feature: dict[str, Any], *,
    row: Any = None, user_id: uuid.UUID | None = None, repair: bool = False,
) -> Any:
    """Validate a GeoJSON Feature and create (row=None) or update a layer row."""
    if spec.write is None or spec.props is None:
        raise ValidationAppError(f"Layer '{spec.name}' is read-only")
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        raise ValidationAppError("Body must be a GeoJSON Feature")

    raw_props = feature.get("properties") or {}
    if row is not None:
        # PATCH semantics: unspecified properties keep their stored values.
        current = to_feature(spec, row)["properties"]
        allowed = set(spec.props.model_fields)
        raw_props = {**{k: v for k, v in current.items() if k in allowed}, **raw_props}
    try:
        props = spec.props.model_validate(raw_props)
    except PydanticValidationError as exc:
        details = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        raise ValidationAppError("Invalid feature properties", details=details) from exc
    values = props.model_dump()
    _check_refs(db, project, values)

    geometry = feature.get("geometry")
    geom = None
    if geometry is not None or row is None:
        geom = parse_geometry(geometry, expected=spec.geom_type, repair=repair)

    for col, kind in spec.extra_geoms:
        g = values.pop(col, None)
        values[col] = to_db(parse_geometry(g, expected=kind, repair=repair)) if g else None

    if row is None:
        row = spec.model(project_id=project.id, created_by_id=user_id)
        db.add(row)
    for key, value in values.items():
        setattr(row, key, value)
    if geom is not None:
        setattr(row, spec.geom_attr, to_db(geom))
        if spec.metric == "area":
            row.area_m2 = area_m2(geom, project.metric_crs_epsg)
        elif spec.metric == "length":
            row.length_m = length_m(geom, project.metric_crs_epsg)
    return row
