import asyncio
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.api.auth import hash_token
from tutor.config import Settings

ORIGIN = {"Origin": "http://testserver"}
GITHUB_USER = {"id": 42, "login": "octo"}


def make_settings(**overrides) -> Settings:
    values = {
        "allowed_hosts": ["testserver"],
        "secret_key": "test-secret",
        "debug": True,
        "dev_login": True,
        "github_client_id": "client-id",
        "github_client_secret": "client-secret",
        "public_url": "http://testserver",
    }
    return Settings(_env_file=None, **{**values, **overrides})


@pytest.fixture
def client():
    with TestClient(create_app(make_settings()), base_url="http://testserver") as test_client:
        yield test_client


def dev_login(client: TestClient) -> None:
    assert client.post("/auth/dev-login", headers=ORIGIN).status_code == 200


def mock_github(client: TestClient, handler) -> None:
    transport = httpx.MockTransport(handler)
    client.app.state.http_client_factory = lambda: httpx.AsyncClient(transport=transport)


def github_ok(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/login/oauth/access_token":
        return httpx.Response(200, json={"access_token": "gho_secret"})
    assert request.headers["authorization"] == "Bearer gho_secret"
    return httpx.Response(200, json=GITHUB_USER)


def start_oauth(client: TestClient) -> str:
    response = client.get("/auth/login", follow_redirects=False)
    location = urlsplit(response.headers["location"])
    assert location.netloc == "github.com"
    query = parse_qs(location.query)
    assert query["client_id"] == ["client-id"]
    assert query["redirect_uri"] == ["http://testserver/auth/callback"]
    return query["state"][0]


def test_unauthenticated_requests_are_rejected(client):
    assert client.post("/sessions", json={}).status_code == 401
    assert client.get("/reviews/today").status_code == 401
    assert client.get("/auth/me").status_code == 401


def test_dev_login_then_full_answer_flow(client, catalog):
    dev_login(client)
    assert client.get("/auth/me").json() == {"login": "dev"}
    created = client.post("/sessions", json={"skill": "ties"}, headers=ORIGIN)
    assert created.status_code == 201
    question = created.json()["question"]
    event = {
        "event_id": str(uuid4()),
        "type": "answer",
        "question_id": question["id"],
        "question_version": question["version"],
        "sql": catalog.get(question["id"]).reference_sql,
    }
    path = f"/sessions/{created.json()['id']}/events"
    result = client.post(path, json=event, headers=ORIGIN).json()
    assert result["correct"] is True
    assert result["session"]["status"] == "completed"
    assert client.get("/reviews/today").json() == []


def test_bearer_token_works_without_cookie(client):
    dev_login(client)
    created = client.post("/tokens", json={"name": "cli"}, headers=ORIGIN)
    token = created.json()["token"]
    assert token.startswith("hl_")
    client.cookies.clear()
    auth = {"Authorization": f"Bearer {token}"}
    assert client.post("/sessions", json={}, headers=auth).status_code == 201
    assert client.get("/auth/me", headers=auth).json() == {"login": "dev"}
    assert client.get("/auth/me", headers={"Authorization": "Bearer hl_wrong"}).status_code == 401


def test_bad_authorization_header_does_not_fall_back_to_cookie(client):
    dev_login(client)
    assert client.get("/auth/me", headers={"Authorization": "Bearer hl_wrong"}).status_code == 401


def test_tokens_endpoint_rejects_bearer_only(client):
    dev_login(client)
    token = client.post("/tokens", json={"name": "cli"}, headers=ORIGIN).json()["token"]
    client.cookies.clear()
    response = client.post(
        "/tokens", json={"name": "more"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401


def test_cookie_writes_need_same_origin(client):
    dev_login(client)
    assert (
        client.post("/sessions", json={}, headers={"Origin": "https://evil.example"}).status_code
        == 403
    )
    assert client.post("/sessions", json={}, headers={"Origin": "null"}).status_code == 403
    assert client.post("/sessions", json={}).status_code == 403
    assert client.post("/sessions", json={}, headers=ORIGIN).status_code == 201
    same_site = {"Sec-Fetch-Site": "same-origin"}
    assert client.post("/sessions", json={}, headers=same_site).status_code == 201
    assert client.get("/auth/me").status_code == 200  # reads are not checked


def test_cross_user_session_is_not_found(client):
    dev_login(client)
    session_id = client.post("/sessions", json={}, headers=ORIGIN).json()["id"]
    repo = client.app.state.repo
    other = asyncio.run(repo.upsert_github_user(7, "mallory"))
    asyncio.run(repo.create_api_token(other, "t", hash_token("hl_other")))
    auth = {"Authorization": "Bearer hl_other"}
    assert client.get(f"/sessions/{session_id}", headers=auth).status_code == 404
    assert client.get(f"/sessions/{session_id}").status_code == 200


def test_oauth_happy_path(client):
    mock_github(client, github_ok)
    state = start_oauth(client)
    response = client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/"
    assert client.get("/auth/me").json() == {"login": "octo"}
    # State is single use.
    assert client.get(f"/auth/callback?code=abc&state={state}").status_code == 400


def test_oauth_rejects_bad_or_missing_state(client):
    mock_github(client, github_ok)
    assert client.get("/auth/callback?code=abc&state=nope").status_code == 400
    start_oauth(client)
    assert client.get("/auth/callback?code=abc&state=wrong").status_code == 400
    assert client.get("/auth/callback?code=abc").status_code == 400
    assert client.get("/auth/me").status_code == 401


def test_oauth_github_failure_is_generic(client):
    def failing(request):
        return httpx.Response(200, json={"error": "bad_verification_code", "secret": "leak"})

    mock_github(client, failing)
    state = start_oauth(client)
    response = client.get(f"/auth/callback?code=abc&state={state}")
    assert response.status_code == 400
    assert "leak" not in response.text
    assert client.get("/auth/me").status_code == 401


def test_login_changes_session_cookie(client):
    mock_github(client, github_ok)
    state = start_oauth(client)
    before = client.cookies.get("hl_session")
    client.get(f"/auth/callback?code=abc&state={state}")
    assert client.cookies.get("hl_session") != before


def test_logout_clears_session(client):
    dev_login(client)
    assert client.post("/auth/logout", headers=ORIGIN).status_code == 204
    assert client.get("/auth/me").status_code == 401


def test_login_unavailable_when_not_configured():
    settings = make_settings(github_client_id=None)
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        assert client.get("/auth/login", follow_redirects=False).status_code == 503


def test_dev_login_absent_outside_debug():
    settings = make_settings(debug=False)
    with TestClient(create_app(settings), base_url="https://testserver") as client:
        assert (
            client.post("/auth/dev-login", headers={"Origin": "https://testserver"}).status_code
            == 404
        )


def test_secret_key_required_outside_debug():
    with pytest.raises(RuntimeError):
        create_app(make_settings(debug=False, secret_key=None))


def test_request_id_and_generic_500():
    app = create_app(make_settings())

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret detail")

    with TestClient(app, base_url="http://testserver", raise_server_exceptions=False) as client:
        response = client.get("/boom")
        assert response.status_code == 500
        assert response.json() == {"detail": "Internal server error"}
        assert "secret detail" not in response.text
        assert response.headers["x-request-id"]
        assert response.headers["x-frame-options"] == "DENY"
        assert client.get("/healthz").headers["x-request-id"] != response.headers["x-request-id"]
