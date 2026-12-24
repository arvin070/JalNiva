"""Dependency health checks, kept separate from HTTP so workers/scripts can reuse them."""

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

from app.core.logging import get_logger
from app.db.redis import check_redis
from app.db.session import check_database

log = get_logger(__name__)

HealthCheck = Callable[[], dict[str, str]]


class ComponentHealth(BaseModel):
    status: Literal["ok", "error"]
    latency_ms: float
    details: dict[str, str] = {}
    error: str | None = None


class HealthReport(BaseModel):
    status: Literal["ok", "degraded"]
    service: str
    version: str
    environment: str
    checked_at: datetime
    components: dict[str, ComponentHealth]


def default_checks() -> dict[str, HealthCheck]:
    return {"database": check_database, "redis": check_redis}


def run_checks(checks: dict[str, HealthCheck]) -> dict[str, ComponentHealth]:
    results: dict[str, ComponentHealth] = {}
    for name, check in checks.items():
        start = time.perf_counter()
        try:
            details = check()
            results[name] = ComponentHealth(
                status="ok", latency_ms=_ms(start), details=details
            )
        except Exception as exc:  # any failure means the component is unhealthy
            log.warning("health_check_failed", extra={"component": name, "error": str(exc)})
            results[name] = ComponentHealth(
                status="error", latency_ms=_ms(start), error=type(exc).__name__
            )
    return results


def build_report(
    checks: dict[str, HealthCheck], *, service: str, version: str, environment: str
) -> HealthReport:
    components = run_checks(checks)
    overall = "ok" if all(c.status == "ok" for c in components.values()) else "degraded"
    return HealthReport(
        status=overall,
        service=service,
        version=version,
        environment=environment,
        checked_at=datetime.now(UTC),
        components=components,
    )


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 2)
