"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import sessionmaker

from app.api.health import probe_router
from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware
from app.db.session import get_engine
from app.processing import jobs, registry  # noqa: F401  (registers job handlers)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)
    log = get_logger("jalniva")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        log.info("startup", extra={"environment": settings.environment})
        if settings.recover_jobs_on_startup:
            try:
                n = jobs.recover_jobs(settings, sessionmaker(bind=get_engine(),
                                                             expire_on_commit=False))
                if n:
                    log.warning("jobs_recovered", extra={"count": n})
            except Exception:  # the API must start even if the database is down
                log.exception("job_recovery_failed")
        yield
        jobs.shutdown()
        log.info("shutdown")

    app = FastAPI(
        title=f"{settings.app_name} API",
        version=settings.app_version,
        debug=settings.debug,
        openapi_url=f"{settings.api_v1_prefix}/openapi.json",
        docs_url=f"{settings.api_v1_prefix}/docs",
        redoc_url=None,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["x-request-id"],
    )
    # Added last so it is outermost: every response, including errors, gets a request id.
    app.add_middleware(RequestContextMiddleware)

    register_exception_handlers(app)
    app.include_router(probe_router)
    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
