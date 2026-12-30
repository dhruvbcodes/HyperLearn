import asyncio

import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.api.auth import hash_token
from tutor.config import Settings


@pytest.fixture
def client():
    settings = Settings(_env_file=None, allowed_hosts=["testserver"], secret_key="test-secret")  # noqa: S106
    with TestClient(create_app(settings)) as test_client:
        repo = test_client.app.state.repo
        user_id = asyncio.run(repo.upsert_github_user(1, "tester"))
        asyncio.run(repo.create_api_token(user_id, "t", hash_token("hl_test")))
        test_client.headers["Authorization"] = "Bearer hl_test"
        yield test_client


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("get", "/vaults", None),
        ("post", "/search", {"query": "x"}),
        ("post", "/explain", {"query": "x"}),
        ("post", "/vaults/v/sync/plan", {"manifest": {}}),
    ],
)
def test_notes_need_a_database(client, method, url, body):
    response = getattr(client, method)(url, **({"json": body} if body else {}))
    assert response.status_code == 503
    assert response.json() == {"detail": "Notes need a database"}


def test_export_still_works_without_notes(client):
    response = client.get("/reviews/export.md")
    assert response.status_code == 200 and "## ties" in response.text
    assert "Related notes" not in response.text


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("get", "/decks", None),
        ("post", "/decks", {"topic": "x"}),
        ("delete", "/decks/deck-1", None),
        ("get", "/vaults/v/folders", None),
    ],
)
def test_decks_need_a_database(client, method, url, body):
    response = client.request(method, url, json=body)
    assert response.status_code == 503
    assert response.json() == {"detail": "Notes need a database"}


def test_sessions_and_progress_work_without_decks(client):
    assert client.post("/sessions", json={"skill": "ties"}).status_code == 201
    assert client.post("/sessions", json={"skill": "deck-nothing"}).status_code == 404
    assert client.get("/progress").status_code == 200
