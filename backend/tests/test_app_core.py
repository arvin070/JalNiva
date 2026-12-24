import json
import logging

from fastapi import APIRouter

from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.core.logging import JsonFormatter, RequestIdFilter, request_id_ctx


def test_api_is_versioned(client):
    r = client.get("/api/v1/version")
    assert r.status_code == 200
    assert r.json()["api_version"] == "v1"
    assert client.get("/api/v1/openapi.json").status_code == 200
    assert client.get("/version").status_code == 404


def test_request_id_generated_and_echoed(client):
    generated = client.get("/health/live").headers["x-request-id"]
    assert len(generated) == 32
    r = client.get("/health/live", headers={"x-request-id": "trace-123"})
    assert r.headers["x-request-id"] == "trace-123"


def test_unsafe_request_id_is_replaced(client):
    r = client.get("/health/live", headers={"x-request-id": "bad id\nwith newline"})
    assert r.headers["x-request-id"] != "bad id\nwith newline"


def test_not_found_uses_error_envelope(client):
    r = client.get("/api/v1/does-not-exist")
    assert r.status_code == 404
    err = r.json()["error"]
    assert err["code"] == "not_found"
    assert err["request_id"] == r.headers["x-request-id"]


def _add_test_routes(app):
    router = APIRouter()

    @router.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail")

    @router.get("/missing")
    def missing():
        raise NotFoundError("Watershed not found", details={"id": 7})

    @router.get("/typed")
    def typed(n: int):
        return {"n": n}

    app.include_router(router, prefix="/api/v1/_test")


def test_app_error_mapped(app, client):
    _add_test_routes(app)
    r = client.get("/api/v1/_test/missing")
    assert r.status_code == 404
    assert r.json()["error"] == {
        "code": "not_found",
        "message": "Watershed not found",
        "details": {"id": 7},
        "request_id": r.headers["x-request-id"],
    }


def test_unhandled_error_hides_internals(app, client):
    _add_test_routes(app)
    r = client.get("/api/v1/_test/boom")
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"
    assert "secret" not in r.text
    assert "x-request-id" in r.headers


def test_validation_error_envelope(app, client):
    _add_test_routes(app)
    r = client.get("/api/v1/_test/typed", params={"n": "abc"})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert err["details"][0]["loc"] == ["query", "n"]


def test_json_log_formatter_includes_request_id_and_extras():
    token = request_id_ctx.set("req-1")
    try:
        record = logging.LogRecord("t", logging.INFO, __file__, 1, "hello", None, None)
        record.dataset = "srtm"
        RequestIdFilter().filter(record)
        out = json.loads(JsonFormatter().format(record))
    finally:
        request_id_ctx.reset(token)
    assert out["message"] == "hello"
    assert out["request_id"] == "req-1"
    assert out["dataset"] == "srtm"
    assert out["timestamp"].endswith("+00:00")


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "db")
    monkeypatch.setenv("POSTGRES_PORT", "5432")
    monkeypatch.setenv("CORS_ORIGINS", '["http://a.test","http://b.test"]')
    s = Settings(_env_file=None)
    assert s.database_url == "postgresql+psycopg://jalniva:jalniva@db:5432/jalniva"
    assert s.cors_origins == ["http://a.test", "http://b.test"]
