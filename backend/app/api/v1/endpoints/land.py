"""M17 land ownership APIs: parcels (PII-restricted), ownership verification, analysis."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from geoalchemy2.shape import to_shape
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.api.v1.endpoints.recommendations import load_candidates
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission, has_permission
from app.ingest.storage import ObjectStore
from app.land import analysis as land
from app.models.base import utcnow
from app.models.geo import LandParcel
from app.models.hydro import AnalysisResult
from app.processing.jobs import params_hash, software_versions
from app.services import audit

router = APIRouter(prefix="/projects/{project_id}/land", tags=["land and cadastre"])
Restricted = Annotated[ProjectContext,
                       Depends(require_project(Permission.DATASET_READ_RESTRICTED))]
Siter = Annotated[ProjectContext, Depends(require_project(Permission.SITE_WRITE))]
Updater = Annotated[ProjectContext, Depends(require_project(Permission.GEODATA_WRITE))]

REDACTED = "[restricted: requires land:pii_read]"


def parcel_out(p: LandParcel, pii: bool) -> dict[str, Any]:
    return {"type": "Feature", "id": str(p.id), "geometry": to_shape(p.geom).__geo_interface__,
            "properties": {
                "survey_number": p.survey_number, "subdivision": p.subdivision,
                "village": p.village, "taluk": p.taluk, "district": p.district,
                "land_classification": p.land_classification,
                "ownership_category": p.ownership_type,
                "ownership_category_in_record": p.ownership_category_source,
                "is_disputed": p.is_disputed, "ownership_verified": p.ownership_verified,
                "verification_source": p.verification_source,
                "record_reference": p.record_reference, "area_m2": p.area_m2,
                "is_demo": p.is_demo,
                "owner_details": p.owner_details if pii else (
                    {k: REDACTED for k in (p.owner_details or {})} or None)}}


@router.get("/parcels")
def parcels(request: Request, ctx: Restricted, db: DB, village: str | None = None,
            survey_number: str | None = None):
    """Cadastral parcels. Owner details are shown only to roles with land:pii_read, and
    every such disclosure is audited."""
    q = select(LandParcel).where(LandParcel.project_id == ctx.project.id)
    if village:
        q = q.where(LandParcel.village == village)
    if survey_number:
        q = q.where(LandParcel.survey_number == survey_number)
    rows = db.scalars(q.order_by(LandParcel.village, LandParcel.survey_number)).all()
    pii = has_permission(ctx.role, Permission.LAND_PII_READ)
    if pii and rows:
        audit.record(db, "land.pii_access", actor=ctx.auth.user, request=request,
                     entity_type="land_parcel", project_id=ctx.project.id,
                     organization_id=ctx.project.organization_id,
                     details={"parcels": len(rows), "village": village})
        db.commit()
    return {"type": "FeatureCollection", "features": [parcel_out(p, pii) for p in rows],
            "personal_information": "included" if pii else "redacted", "note": land.NOTE}


class VerifyIn(BaseModel):
    verification_source: str = Field(min_length=10, max_length=300,
                                     description="Record checked, e.g. 'Chitta extract dated …'")


@router.post("/parcels/{parcel_id}/verify")
def verify(parcel_id: uuid.UUID, body: VerifyIn, request: Request, ctx: Updater, db: DB):
    """Mark ownership verified against a named record (the category itself is unchanged)."""
    p = db.get(LandParcel, parcel_id)
    if p is None or p.project_id != ctx.project.id:
        raise NotFoundError("Parcel not found")
    p.ownership_verified, p.verification_source = True, body.verification_source
    p.updated_at = utcnow()
    audit.record(db, "land.verify", actor=ctx.auth.user, request=request,
                 entity_type="land_parcel", entity_id=p.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"source": body.verification_source})
    db.commit()
    return parcel_out(p, has_permission(ctx.role, Permission.LAND_PII_READ))


class AnalyseIn(BaseModel):
    candidate_ids: list[uuid.UUID] | None = None
    candidate_job_id: uuid.UUID | None = None
    flow_job_id: uuid.UUID | None = None
    dem_version_id: uuid.UUID | None = None
    footprint_radius_m: dict[str, float] = Field(default_factory=dict)
    water_height_m: dict[str, float] = Field(default_factory=dict)
    access_routes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    feasibility_scores: dict[str, float] = Field(default_factory=dict)


@router.post("/analyse")
def analyse(body: AnalyseIn, request: Request, ctx: Siter, db: DB, settings: Config):
    cands = load_candidates(db, ctx.project.id, body.candidate_ids, body.candidate_job_id)
    params = body.model_dump(mode="json", exclude_none=True)
    res = land.analyse(db, ObjectStore(settings.storage_dir), ctx.project, cands, params)
    row = AnalysisResult(project_id=ctx.project.id, kind="land_analysis", params=params,
                         params_hash=params_hash("land", params, []),
                         inputs=[{"candidate_id": str(c.id)} for c in cands], result=res,
                         software=software_versions(), created_by_id=ctx.auth.user.id)
    db.add(row)
    audit.record(db, "land.analyse", actor=ctx.auth.user, request=request,
                 entity_type="analysis_result", entity_id=row.id, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id, details={"candidates": len(cands)})
    db.commit()
    return {"id": str(row.id), **res}


@router.get("/analyses/{result_id}")
def get_analysis(result_id: uuid.UUID, ctx: Siter, db: DB):
    r = db.get(AnalysisResult, result_id)
    if r is None or r.project_id != ctx.project.id or r.kind != "land_analysis":
        raise NotFoundError("Land analysis not found")
    return {"id": str(r.id), "created_at": r.created_at.isoformat(), **r.result}
