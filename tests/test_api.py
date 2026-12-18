import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.config import Settings


@pytest.fixture
def client():
    settings = Settings(_env_file=None, allowed_hosts=["testserver"], max_body_bytes=1_000)
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def test_health_and_security_headers(client):
    response = client.get("/healthz")
    assert response.json() == {"status": "ok"}
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in response.headers["content-security-policy"]


def test_index_page(client):
    assert "Start session" in client.get("/").text


def test_docs_disabled_outside_debug(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_untrusted_host_rejected(client):
    assert client.get("/healthz", headers={"host": "evil.example"}).status_code == 400


def test_large_body_rejected(client):
    response = client.post("/sessions", content=b"x" * 2_000)
    assert response.status_code == 413
    assert response.headers["x-frame-options"] == "DENY"


def test_unknown_fields_rejected(client):
    assert client.post("/sessions", json={"admin": True}).status_code == 422
