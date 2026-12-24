import os
import uuid
from collections.abc import Iterator

import pytest
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.session import get_db
from app.main import create_app
from app.models.auth import Membership, Organization, Role, User
from app.services.health import default_checks

# Database tests run against a real PostgreSQL + PostGIS (docker compose up -d db).
# A throwaway database is created, migrated with Alembic, and dropped afterwards.
TEST_DB_URL = os.environ.get(
    "JALNIVA_TEST_DATABASE_URL",
    "postgresql+psycopg://jalniva:jalniva@localhost:5433/jalniva_test",
)
TEST_PASSWORD = "Test-Password-2026!"


def _ok_checks():
    return {
        "database": lambda: {"postgres_version": "16.4", "postgis_version": "3.4.3"},
        "redis": lambda: {"redis_version": "7.4.1"},
    }


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(environment="test", log_format="console", _env_file=None,
                    storage_dir=str(tmp_path / "storage"), processing_mode="inline",
                    recover_jobs_on_startup=False)


@pytest.fixture
def app(settings):
    application = create_app(settings)
    application.dependency_overrides[get_settings] = lambda: settings
    application.dependency_overrides[default_checks] = _ok_checks
    log = os.environ.get("JALNIVA_ROUTE_LOG")
    if log:  # M37 audit: record which API operations the tests exercise, with status
        @application.middleware("http")
        async def _route_log(request, call_next):
            response = await call_next(request)
            route = request.scope.get("route")
            if route is not None:
                with open(log, "a") as fh:
                    fh.write(f"{request.method} {route.path} {response.status_code}\n")
            return response
    return application


@pytest.fixture
def client(app):
    # raise_server_exceptions=False so the 500 handler is exercised like in production.
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


# ---- database ---------------------------------------------------------------------


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    url = make_url(TEST_DB_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT",
                          connect_args={"connect_timeout": 3})
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    except Exception as exc:
        admin.dispose()
        pytest.skip(f"PostgreSQL/PostGIS not reachable for DB tests ({type(exc).__name__}); "
                    "run `docker compose up -d db`")

    os.environ.update(
        POSTGRES_HOST=url.host, POSTGRES_PORT=str(url.port), POSTGRES_DB=url.database,
        POSTGRES_USER=url.username, POSTGRES_PASSWORD=url.password or "",
    )
    get_settings.cache_clear()
    cfg = AlembicConfig(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("script_location",
                        os.path.join(os.path.dirname(__file__), "..", "alembic"))
    command.upgrade(cfg, "head")

    engine = create_engine(url)
    yield engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
    admin.dispose()
    get_settings.cache_clear()


@pytest.fixture
def db(db_engine) -> Iterator[Session]:
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    session = factory()
    yield session
    session.close()
    with db_engine.begin() as conn:
        tables = conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "AND tablename NOT IN ('spatial_ref_sys', 'alembic_version')"
        )).scalars().all()
        if tables:
            conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))


@pytest.fixture
def api(app, db_engine, db) -> Iterator[TestClient]:
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    def _get_db():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


class Factory:
    def __init__(self, db: Session, api: TestClient) -> None:
        self.db, self.api = db, api

    def org(self, name: str = "Kanniyakumari District Water Resources") -> Organization:
        org = Organization(name=name, slug=f"org-{uuid.uuid4().hex[:8]}")
        self.db.add(org)
        self.db.commit()
        return org

    def user(self, org: Organization | None, role: Role | None, *, email: str | None = None,
             platform_admin: bool = False) -> User:
        user = User(email=email or f"u{uuid.uuid4().hex[:8]}@example.com",
                    full_name="Test User", password_hash=hash_password(TEST_PASSWORD),
                    is_platform_admin=platform_admin)
        self.db.add(user)
        self.db.flush()
        if org is not None and role is not None:
            self.db.add(Membership(user_id=user.id, organization_id=org.id, role=role))
        self.db.commit()
        return user

    def login(self, user: User) -> dict[str, str]:
        r = self.api.post("/api/v1/auth/login",
                          json={"email": user.email, "password": TEST_PASSWORD})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def project(self, org: Organization, headers: dict[str, str], code: str | None = None,
                **extra) -> dict:
        body = {"organization_id": str(org.id), "code": code or f"P{uuid.uuid4().hex[:6]}".upper(),
                "name": "Test watershed project", **extra}
        r = self.api.post("/api/v1/projects", json=body, headers=headers)
        assert r.status_code == 201, r.text
        return r.json()


    def candidate(self, project_id, structure_type: str, lon: float, lat: float, *,
                  method: str = "stream", score: float = 50.0, evidence: dict | None = None,
                  code: str | None = None):
        """Insert a SYNTHETIC candidate site directly (skips the M06–M11 chain)."""
        from geoalchemy2.shape import from_shape
        from shapely.geometry import Point

        from app.models.geo import CandidateSite
        c = CandidateSite(project_id=project_id, structure_type=structure_type, method=method,
                          candidate_code=code or f"T-{uuid.uuid4().hex[:6]}",
                          suitability_score=score, rationale=evidence or {}, origin="model",
                          is_demo=True, flags=["demonstration_data"],
                          geom=from_shape(Point(lon, lat), srid=4326))
        self.db.add(c)
        self.db.commit()
        return c


@pytest.fixture
def make(db, api) -> Factory:
    return Factory(db, api)
