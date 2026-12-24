"""Unversioned probes for Docker/orchestrators, plus the versioned detailed report.

- GET /health/live   process is up (no dependency checks)
- GET /health/ready  200 when DB + Redis respond, otherwise 503
- GET /api/v1/health detailed report (always 200, status field says ok/degraded)
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.core.config import Settings, get_settings
from app.services.health import HealthCheck, HealthReport, build_report, default_checks

probe_router = APIRouter(prefix="/health", tags=["health"])
v1_router = APIRouter(tags=["health"])

Checks = Annotated[dict[str, HealthCheck], Depends(default_checks)]
Config = Annotated[Settings, Depends(get_settings)]


def _report(checks: dict[str, HealthCheck], s: Settings) -> HealthReport:
    return build_report(
        checks, service=s.app_name, version=s.app_version, environment=s.environment
    )


@probe_router.get("/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@probe_router.get("/ready", response_model=HealthReport)
def ready(response: Response, checks: Checks, settings: Config) -> HealthReport:
    report = _report(checks, settings)
    if report.status != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return report


@v1_router.get("/health", response_model=HealthReport)
def health(checks: Checks, settings: Config) -> HealthReport:
    return _report(checks, settings)
