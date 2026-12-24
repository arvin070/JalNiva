"""SQLAlchemy engine/session management.

Synchronous SQLAlchemy 2.0 + psycopg 3 is used deliberately: the GIS and hydrology
libraries planned for later modules (GDAL, Rasterio, PySheds) and Celery workers are
synchronous, so one sync data layer serves the API and workers alike. FastAPI runs
sync endpoints in its threadpool.
"""

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models (added by later modules)."""


@lru_cache
def get_engine() -> Engine:
    s = get_settings()
    return create_engine(
        s.database_url,
        pool_size=s.db_pool_size,
        max_overflow=s.db_max_overflow,
        pool_pre_ping=True,
        connect_args={"connect_timeout": s.db_connect_timeout_s},
    )


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a session that is always closed."""
    session = _session_factory()()
    try:
        yield session
    finally:
        session.close()


def check_database() -> dict[str, str]:
    """Run a round-trip query and report PostgreSQL / PostGIS versions."""
    with get_engine().connect() as conn:
        pg = conn.execute(text("SHOW server_version")).scalar_one()
        postgis = conn.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'postgis'")
        ).scalar_one_or_none()
    return {"postgres_version": str(pg), "postgis_version": str(postgis) if postgis else "missing"}
