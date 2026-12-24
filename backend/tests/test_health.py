from app.services.health import build_report, default_checks


def test_liveness(client):
    r = client.get("/health/live")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_readiness_ok(client):
    r = client.get("/health/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["components"]["database"]["details"]["postgis_version"] == "3.4.3"
    assert body["environment"] == "test"
    assert body["checked_at"]


def test_readiness_returns_503_when_dependency_down(app, client):
    def broken():
        raise ConnectionError("refused")

    app.dependency_overrides[default_checks] = lambda: {"database": broken}
    r = client.get("/health/ready")
    assert r.status_code == 503
    comp = r.json()["components"]["database"]
    assert comp["status"] == "error"
    # Only the exception type is exposed, never connection strings or messages.
    assert comp["error"] == "ConnectionError"


def test_versioned_health_reports_degraded_with_200(app, client):
    app.dependency_overrides[default_checks] = lambda: {"redis": lambda: 1 / 0}
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "degraded"


def test_build_report_measures_latency():
    report = build_report(
        {"x": lambda: {"k": "v"}}, service="s", version="1", environment="test"
    )
    assert report.status == "ok"
    assert report.components["x"].latency_ms >= 0
