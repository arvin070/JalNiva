"""Checks a running stack end to end (real PostgreSQL/PostGIS and Redis).

Run after `docker compose up -d`:
    cd backend && uv run pytest ../tests/integration -m integration
Skipped automatically when the API is not reachable.
"""

import os

import httpx
import pytest

API = os.environ.get("JALNIVA_API_URL", "http://localhost:8000")

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def api():
    try:
        httpx.get(f"{API}/health/live", timeout=2).raise_for_status()
    except httpx.HTTPError:
        pytest.skip(f"JALNIVA API not reachable at {API}")
    with httpx.Client(base_url=API, timeout=10) as c:
        yield c


def test_ready_with_real_dependencies(api):
    r = api.get("/health/ready")
    assert r.status_code == 200, r.text
    comps = r.json()["components"]
    assert comps["database"]["status"] == "ok"
    assert comps["database"]["details"]["postgis_version"] != "missing"
    assert comps["redis"]["status"] == "ok"


def test_versioned_endpoint(api):
    assert api.get("/api/v1/version").json()["api_version"] == "v1"
