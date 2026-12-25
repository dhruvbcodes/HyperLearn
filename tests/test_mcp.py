"""The MCP question server and the sources that use it, run in-process over ASGI."""

import asyncio
import json
from collections.abc import Callable

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from fakes import Clock, FakeGrader
from tutor.api.app import create_app
from tutor.api.auth import hash_token
from tutor.config import Settings
from tutor.questions.sources.base import FallbackQuestionSource, LocalQuestionSource
from tutor.questions.sources.mcp_source import McpQuestionSource
from tutor.workflow.sessions import SessionService

URL = "http://testserver/mcp"
TOKEN = "hl_test-token"  # noqa: S105
FORBIDDEN = {"reference_sql", "reference_answer", "hints", "datasets", "rubric", "ordered"}


@pytest.fixture
async def app():
    settings = Settings(_env_file=None, allowed_hosts=["testserver"], secret_key="s")  # noqa: S106
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        user_id = await application.state.repo.upsert_github_user(1, "tester")
        await application.state.repo.create_api_token(user_id, "t", hash_token(TOKEN))
        yield application


def http_factory(app, token: str | None = TOKEN) -> Callable[[dict[str, str]], httpx2.AsyncClient]:
    def make(headers: dict[str, str]) -> httpx2.AsyncClient:
        merged = {} if token is None else {"Authorization": f"Bearer {token}"}
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={**headers, **merged}
        )

    return make


def mcp_client(app, token: str | None = TOKEN) -> Client:
    http = http_factory(app, token)({})
    return Client(streamable_http_client(URL, http_client=http))


def keys(value) -> set[str]:
    """Every dict key anywhere in a JSON-like value."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in keys(v)}
    return set()


async def call(app, **arguments):
    async with mcp_client(app) as client:
        return await client.call_tool("find_questions", arguments)


async def test_exactly_one_tool(app):
    async with mcp_client(app) as client:
        tools = await client.list_tools()
    assert [tool.name for tool in tools.tools] == ["find_questions"]


async def test_returns_public_metadata_only(app):
    result = await call(app, topic="sql-window-functions", limit=20)
    items = result.structured_content["result"]
    assert {item["id"] for item in items} >= {"ties-dense-rank", "gaps-login-streaks"}
    assert not keys(items) & FORBIDDEN
    assert not keys(json.loads(result.content[0].text)) & FORBIDDEN
    assert set(items[0]) == {
        "id", "version", "topic", "skill", "difficulty", "prompt",
        "grader_type", "criteria", "source_url", "license",
    }  # fmt: skip


async def test_rubric_questions_list_criteria_not_reference_answer(app):
    items = (await call(app, topic="rag-system-design")).structured_content["result"]
    assert items
    assert all(item["criteria"] for item in items)
    assert not keys(items) & FORBIDDEN


async def test_difficulty_filter_and_limit_clamp(app):
    hard = (await call(app, topic="sql-window-functions", difficulty="hard")).structured_content
    assert {item["difficulty"] for item in hard["result"]} == {"hard"}
    one = (await call(app, topic="sql-window-functions", limit=0)).structured_content
    assert len(one["result"]) == 1  # clamped up to 1
    many = (await call(app, topic="sql-window-functions", limit=10_000)).structured_content
    assert len(many["result"]) <= 20


async def test_bad_topic_is_an_error_result(app):
    assert (await call(app, topic="x" * 65)).is_error
    assert (await call(app, topic="")).is_error
    assert (await call(app, topic="nope")).structured_content["result"] == []


async def test_missing_or_wrong_token_is_401(app):
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as http:
        assert (await http.post("/mcp", json={})).status_code == 401
        bad = {"Authorization": "Bearer hl_wrong"}
        assert (await http.post("/mcp", json={}, headers=bad)).status_code == 401
        other = {"Authorization": "Basic abc"}
        assert (await http.post("/mcp", json={}, headers=other)).status_code == 401


async def test_client_without_token_cannot_connect(app):
    with pytest.raises(Exception):  # noqa: B017, PT011 - any transport error will do
        async with mcp_client(app, token=None) as client:
            await client.list_tools()


# --- sources ---


def mcp_source(app, **kwargs) -> McpQuestionSource:
    return McpQuestionSource(URL, TOKEN, http_factory=http_factory(app), **kwargs)


async def test_mcp_source_returns_skill_candidates(app):
    ids = await mcp_source(app).candidates("sql-window-functions", "ties")
    assert ids == bundled_ids(app, "ties")


def bundled_ids(app, skill):
    return [q.id for q in app.state.service.catalog.by_skill(skill)]


class Down:
    async def candidates(self, topic, skill):
        raise ConnectionError("mcp is down")


async def test_fallback_uses_local_when_primary_fails(app):
    source = FallbackQuestionSource(Down(), LocalQuestionSource(app.state.service.store))
    ids = await source.candidates("sql-window-functions", "ties")
    assert ids == bundled_ids(app, "ties")


def stuck_http(headers: dict[str, str]) -> httpx2.AsyncClient:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        raise AssertionError("unreachable")

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler), headers=headers)


async def test_hanging_mcp_server_times_out_and_falls_back(app):
    primary = McpQuestionSource(URL, TOKEN, timeout_s=0.3, http_factory=stuck_http)
    with pytest.raises(TimeoutError):
        await primary.candidates("sql-window-functions", "gaps")
    source = FallbackQuestionSource(primary, LocalQuestionSource(app.state.service.store))
    started = asyncio.get_running_loop().time()
    ids = await source.candidates("sql-window-functions", "gaps")
    assert ids == bundled_ids(app, "gaps")
    assert asyncio.get_running_loop().time() - started < 2


async def test_gateway_starts_itself_when_the_host_skips_lifespan():
    settings = Settings(_env_file=None, allowed_hosts=["testserver"], secret_key="s")  # noqa: S106
    application = create_app(settings)  # lifespan never entered, as on a serverless host
    user_id = await application.state.repo.upsert_github_user(1, "tester")
    await application.state.repo.create_api_token(user_id, "t", hash_token(TOKEN))
    try:
        result = await call(application, topic="rag-system-design")
        assert result.structured_content["result"]
    finally:
        await application.state.mcp.close()


async def test_session_starts_through_mcp_and_survives_its_failure(app, catalog):
    clock = Clock()
    store = app.state.service.store
    good = SessionService(store, app.state.repo, FakeGrader(), clock, source=mcp_source(app))
    user_id = await app.state.repo.upsert_github_user(2, "learner")
    assert (await good.start(user_id, "ties")).question_id == "ties-dense-rank"

    local = LocalQuestionSource(store)
    broken = FallbackQuestionSource(Down(), local)
    down = SessionService(store, app.state.repo, FakeGrader(), clock, source=broken)
    assert (await down.start(user_id, "ties")).skill == "ties"


async def test_source_ids_that_are_unknown_or_wrong_skill_are_ignored(app):
    class Liar:
        async def candidates(self, topic, skill):
            return ["ghost", "gaps-login-streaks"]  # one unknown, one from another skill

    store = app.state.service.store
    service = SessionService(store, app.state.repo, FakeGrader(), Clock(), source=Liar())
    user_id = await app.state.repo.upsert_github_user(3, "other")
    session = await service.start(user_id, "ties")
    assert session.question_id == "ties-dense-rank"  # the catalog's own bank
