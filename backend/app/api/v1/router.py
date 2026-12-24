"""Aggregates all /api/v1 routers. Later modules register their routers here."""

from fastapi import APIRouter

from app.api.health import v1_router as health_router
from app.api.v1.endpoints import (
    assistant,
    audit_logs,
    auth,
    boq,
    candidates,
    catalog,
    compliance,
    costing,
    design,
    digital_model,
    documents,
    dpr,
    drainage,
    environment,
    execution,
    feasibility,
    field,
    groundwater,
    hazards,
    hydrology,
    ingest,
    land,
    layers,
    letters,
    mcda,
    meta,
    ml,
    organizations,
    permits,
    physical,
    portfolio,
    processing,
    project_versions,
    projects,
    recommendations,
    results,
    runoff,
    scenarios,
    terrain,
    users,
    viz,
    water_storage,
)

api_v1_router = APIRouter()
api_v1_router.include_router(health_router)
api_v1_router.include_router(meta.router)
# M02
api_v1_router.include_router(auth.router)
api_v1_router.include_router(users.router)
api_v1_router.include_router(organizations.router)
api_v1_router.include_router(projects.router)
api_v1_router.include_router(audit_logs.router)
# M03
api_v1_router.include_router(layers.router)
api_v1_router.include_router(project_versions.router)
api_v1_router.include_router(catalog.router)
# M04
api_v1_router.include_router(ingest.router)
# M05
api_v1_router.include_router(processing.router)
api_v1_router.include_router(processing.qa_router)
# M06
api_v1_router.include_router(terrain.router)
# M07
api_v1_router.include_router(hydrology.router)
# M08
api_v1_router.include_router(drainage.router)
# M09
api_v1_router.include_router(runoff.router)
api_v1_router.include_router(runoff.ref_router)
# M10
api_v1_router.include_router(groundwater.router)
# M11
api_v1_router.include_router(candidates.router)
# M12
api_v1_router.include_router(recommendations.router)
# M13
api_v1_router.include_router(mcda.router)
# M14
api_v1_router.include_router(ml.router)
# M15
api_v1_router.include_router(hazards.router)
# M16
api_v1_router.include_router(environment.router)
# M17
api_v1_router.include_router(land.router)
# M18
api_v1_router.include_router(compliance.router)
# M19
api_v1_router.include_router(feasibility.router)
# M20
api_v1_router.include_router(design.router)
# M21
api_v1_router.include_router(water_storage.router)
# M22
api_v1_router.include_router(scenarios.router)
# M23
api_v1_router.include_router(viz.router)
# M24
api_v1_router.include_router(physical.router)
# M25
api_v1_router.include_router(boq.router)
api_v1_router.include_router(digital_model.router)  # M24
api_v1_router.include_router(costing.org_router)  # M26
api_v1_router.include_router(costing.router)  # M26
api_v1_router.include_router(portfolio.router)  # M27
api_v1_router.include_router(execution.router)  # M28
api_v1_router.include_router(documents.router)  # M29
api_v1_router.include_router(letters.router)  # M30
api_v1_router.include_router(permits.router)  # M31
api_v1_router.include_router(dpr.router)  # M32
api_v1_router.include_router(results.router)  # M33 dashboards
api_v1_router.include_router(assistant.router)  # M34
api_v1_router.include_router(field.router)  # M35
