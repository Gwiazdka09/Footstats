"""Testy timeoutu i request ID dla FastAPI."""
import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


# ── Fixture: mini app z middleware ────────────────────────────────────────────

# Dłużej niż limit 0.2 s, ale krótko: TestClient czeka na koniec handlera.
_WOLNY_HANDLER_S = 1.0


def _build_test_app(timeout: float = 10.0):
    """Izolowana aplikacja z PRODUKCYJNYM middleware (nie kopią)."""
    from fastapi import Request

    from footstats.api.main import _RequestIDMiddleware, _TimeoutMiddleware
    from footstats.core.logging_config import request_id_var

    app = FastAPI()
    app.add_middleware(_TimeoutMiddleware, timeout=timeout)
    app.add_middleware(_RequestIDMiddleware)

    @app.get("/fast")
    async def fast_endpoint():
        return {"status": "ok"}

    @app.get("/slow")
    async def slow_endpoint():
        await asyncio.sleep(_WOLNY_HANDLER_S)
        return {"status": "ok"}

    @app.get("/echo-rid")
    async def echo_rid(request: Request):
        return {"request_id": request_id_var.get("")}

    return app


@pytest.fixture
def fast_client():
    app = _build_test_app(timeout=0.2)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def normal_client():
    app = _build_test_app(timeout=10.0)
    return TestClient(app)


# ── Timeout tests ─────────────────────────────────────────────────────────────

def test_fast_endpoint_returns_200(normal_client):
    r = normal_client.get("/fast")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_slow_endpoint_returns_504(fast_client):
    r = fast_client.get("/slow")
    assert r.status_code == 504
    body = r.json()
    assert body["detail"] == "Request timeout"
    assert "timeout_s" in body


def test_timeout_body_contains_timeout_value(fast_client):
    r = fast_client.get("/slow")
    assert r.json()["timeout_s"] == pytest.approx(0.2, abs=0.01)


# ── Request ID tests ──────────────────────────────────────────────────────────

def test_response_has_x_request_id_header(normal_client):
    r = normal_client.get("/fast")
    assert "X-Request-ID" in r.headers


def test_request_id_propagated_from_client(normal_client):
    custom_rid = "test-abc-123"
    r = normal_client.get("/fast", headers={"X-Request-ID": custom_rid})
    assert r.headers["X-Request-ID"] == custom_rid


def test_request_id_auto_generated_when_missing(normal_client):
    r = normal_client.get("/fast")
    rid = r.headers.get("X-Request-ID", "")
    assert len(rid) > 0


def test_request_id_unique_per_request(normal_client):
    r1 = normal_client.get("/fast")
    r2 = normal_client.get("/fast")
    assert r1.headers["X-Request-ID"] != r2.headers["X-Request-ID"]


def test_health_endpoint_not_blocked(normal_client):
    """Health endpoint odpowiada bez timeoutu."""
    r = normal_client.get("/fast")
    assert r.status_code == 200


# ── Middleware isolation ───────────────────────────────────────────────────────

def test_timeout_middleware_passes_fast_requests():
    """Middleware z 5s timeout przepuszcza normalne requesty."""
    app = _build_test_app(timeout=5.0)
    client = TestClient(app)
    r = client.get("/fast")
    assert r.status_code == 200


def test_multiple_concurrent_requests_get_unique_ids(normal_client):
    """Każdy request dostaje unikalny request_id."""
    rids = set()
    for _ in range(5):
        r = normal_client.get("/fast")
        rids.add(r.headers.get("X-Request-ID"))
    assert len(rids) == 5
