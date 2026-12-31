import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tutor.api.app import PAGES, create_app
from tutor.api.auth import hash_token
from tutor.api.security import SECURITY_HEADERS
from tutor.config import Settings


@pytest.fixture
def client():
    settings = Settings(
        _env_file=None,
        allowed_hosts=["testserver"],
        max_body_bytes=1_000,
        secret_key="test-secret",  # noqa: S106
    )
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
    token = "hl_test"  # noqa: S105
    repo = client.app.state.repo
    user_id = asyncio.run(repo.upsert_github_user(1, "tester"))
    asyncio.run(repo.create_api_token(user_id, "t", hash_token(token)))
    response = client.post(
        "/sessions", json={"admin": True}, headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 422


def test_session_flow_through_the_workflow(client):
    token = "hl_flow"  # noqa: S105
    repo = client.app.state.repo
    user_id = asyncio.run(repo.upsert_github_user(2, "flow"))
    asyncio.run(repo.create_api_token(user_id, "t", hash_token(token)))
    auth = {"Authorization": f"Bearer {token}"}

    session = client.post("/sessions", json={"skill": "ties"}, headers=auth).json()
    assert session["next_action"] == "answer_or_hint"
    question = session["question"]
    base = {"question_id": question["id"], "question_version": question["version"]}

    hint = client.post(
        f"/sessions/{session['id']}/events",
        json={"event_id": str(uuid4()), "type": "hint", **base},
        headers=auth,
    ).json()
    assert (hint["hint_level"], hint["hints_total"]) == (1, 2)

    stale = client.post(
        f"/sessions/{session['id']}/events",
        json={"event_id": str(uuid4()), "type": "hint", **base | {"question_version": 99}},
        headers=auth,
    )
    assert stale.status_code == 409

    answer = client.post(
        f"/sessions/{session['id']}/events",
        json={"event_id": str(uuid4()), "type": "answer", "sql": "SELECT 1", **base},
        headers=auth,
    ).json()
    assert answer["correct"] is False
    assert answer["session"]["next_action"] == "done"
    assert client.get(f"/sessions/{session['id']}", headers=auth).json()["next_action"] == "done"


@pytest.mark.parametrize("path", PAGES)
def test_every_page_serves_the_app_with_security_headers(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert {name: response.headers[name] for name in SECURITY_HEADERS} == SECURITY_HEADERS
    assert 'id="view-practice"' in response.text
    assert '<script src="/static/router.js" defer></script>' in response.text


@pytest.mark.parametrize("path", ["/app", "/app/unknown", "/app/practice/extra"])
def test_unknown_app_pages_are_not_found(client, path):
    assert client.get(path).status_code == 404


def test_progress_is_still_the_json_api(client):
    response = client.get("/progress")
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/json"
