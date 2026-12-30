"""Own-key providers, checked against a fake HTTP server: fixed hosts, strict schemas, errors."""

import json
import logging

import httpx
import pytest

from tutor.decks.generate import GeneratedDeck
from tutor.grading.rubric import RubricJudgement
from tutor.llm import providers
from tutor.llm.explain import ExplanationOut

KEY = "sk-SENTINEL-do-not-leak-0123456789"
IDS = ["groq", "openai", "gemini", "anthropic"]
REPLY = {"answer": "a", "grounded": True, "cited_ids": [1]}


def openai_reply(content: str, finish: str = "stop", **message) -> dict:
    body = {"role": "assistant", "content": content, **message}
    return {"choices": [{"message": body, "finish_reason": finish}], "usage": {}}


def anthropic_reply(content: str, stop: str = "end_turn") -> dict:
    blocks = [{"type": "thinking", "thinking": ""}, {"type": "text", "text": content}]
    return {"content": blocks, "stop_reason": stop, "usage": {}}


def reply_for(provider: str, content: str) -> dict:
    make = anthropic_reply if provider == "anthropic" else openai_reply
    return make(content)


def client(handler, seen: list[httpx.Request]) -> httpx.AsyncClient:
    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return httpx.AsyncClient(transport=httpx.MockTransport(record))


def answering(status: int, body: object, seen: list, headers: dict | None = None):
    return client(lambda _: httpx.Response(status, json=body, headers=headers), seen)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr(providers, "pause", instant)


def schema_nodes(node: object):
    """Every node of a JSON schema (property names themselves are not keywords)."""
    if isinstance(node, dict):
        yield node
        for key, value in node.items():
            children = value.values() if key == "properties" else [value]
            for child in children:
                yield from schema_nodes(child)
    elif isinstance(node, list):
        for value in node:
            yield from schema_nodes(value)


# Accepted by all four: OpenAI and Groq strict mode, Gemini's subset, Anthropic's subset.
ALLOWED = {"type", "properties", "required", "additionalProperties", "items", "enum", "description"}


@pytest.mark.parametrize("schema", [ExplanationOut, RubricJudgement, GeneratedDeck])
def test_schemas_use_only_what_every_provider_accepts(schema):
    wire = providers.strict_schema(schema)
    for node in schema_nodes(wire):
        assert set(node) <= ALLOWED
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert node["required"] == list(node["properties"])
    assert wire["type"] == "object"


def test_the_table_has_fixed_https_hosts():
    assert list(providers.PROVIDERS) == IDS
    hosts = {p.host for p in providers.PROVIDERS.values()}
    assert hosts == {
        "api.groq.com",
        "api.openai.com",
        "generativelanguage.googleapis.com",
        "api.anthropic.com",
    }
    assert providers.new_client(5).follow_redirects is False


@pytest.mark.parametrize("name", IDS)
async def test_sends_the_key_to_that_provider_only_and_parses(name):
    provider, seen = providers.PROVIDERS[name], []
    fake = answering(200, reply_for(name, json.dumps(REPLY)), seen)
    llm = providers.build_llm(provider, KEY, 5, http_client=fake)
    out = await llm.structured("system words", "user words", ExplanationOut)

    assert out == ExplanationOut(**REPLY)
    [request] = seen
    assert request.url.scheme == "https" and request.url.host == provider.host
    assert KEY not in str(request.url)
    body = json.loads(request.content)
    assert body["model"] == provider.model
    if name == "anthropic":
        assert request.headers["x-api-key"] == KEY and "authorization" not in request.headers
        assert request.headers["anthropic-version"]
        assert body["system"] == "system words" and body["max_tokens"] >= 4000
        assert body["output_config"]["format"]["type"] == "json_schema"
        assert "temperature" not in body
    else:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert body["response_format"]["json_schema"]["strict"] is True
    assert KEY not in repr(llm) and KEY not in str(vars(provider))


def bad_openai():
    yield openai_reply("", "stop")
    yield openai_reply(json.dumps(REPLY), "length")
    yield openai_reply(json.dumps(REPLY), "content_filter")
    yield openai_reply(json.dumps(REPLY), refusal="no")
    yield openai_reply('{"answer": 1}')
    yield {"choices": []}
    yield []


def bad_anthropic():
    yield anthropic_reply("")
    yield anthropic_reply(json.dumps(REPLY), "max_tokens")
    yield anthropic_reply(json.dumps(REPLY), "refusal")
    yield anthropic_reply("not json")
    yield {"content": [], "stop_reason": "end_turn"}


@pytest.mark.parametrize(
    ("name", "body"),
    [("openai", b) for b in bad_openai()] + [("anthropic", b) for b in bad_anthropic()],
)
async def test_refusal_truncation_and_junk_are_failures(name, body):
    llm = providers.build_llm(providers.PROVIDERS[name], KEY, 5, answering(200, body, []))
    with pytest.raises(ValueError, match="unparseable"):
        await llm.structured("s", "u", ExplanationOut)


@pytest.mark.parametrize(
    ("status", "body", "kind", "calls"),
    [
        (401, {}, "refused", 1),
        (403, {}, "refused", 1),
        (402, {}, "quota", 1),
        (429, {}, "quota", 2),
        (500, {}, "unavailable", 2),
        (503, {}, "unavailable", 2),
        (400, {}, "unavailable", 1),
        (302, {}, "unavailable", 1),
        (
            400,
            [{"error": {"status": "INVALID_ARGUMENT", "reason": "API_KEY_INVALID"}}],
            "refused",
            1,
        ),
    ],
)
async def test_http_errors_are_classified_and_say_nothing_secret(status, body, kind, calls, caplog):
    caplog.set_level(logging.DEBUG)
    seen: list = []
    # A provider may echo part of the key in its error; none of the body may travel.
    echo = body if body else {"error": {"message": f"Incorrect API key provided: {KEY}"}}
    fake = answering(status, echo, seen, {"location": "https://evil.example/x"})
    llm = providers.build_llm(providers.PROVIDERS["gemini"], KEY, 5, fake)
    with pytest.raises(providers.ProviderError) as caught:
        await llm.structured("s", "u", ExplanationOut)
    assert caught.value.kind == kind and len(seen) == calls
    assert KEY not in f"{caught.value!r} {caught.value}" and KEY not in caplog.text


@pytest.mark.parametrize(("error", "calls"), [(httpx.ConnectError, 2), (httpx.ReadTimeout, 1)])
async def test_network_failures_retry_only_the_connection(error, calls):
    seen: list = []

    def fail(request):
        raise error(f"boom {KEY}", request=request)

    llm = providers.build_llm(providers.PROVIDERS["openai"], KEY, 5, client(fail, seen))
    with pytest.raises(providers.ProviderError) as caught:
        await llm.structured("s", "u", ExplanationOut)
    assert caught.value.kind == "unavailable" and len(seen) == calls
    assert KEY not in str(caught.value) and caught.value.__cause__ is None


async def test_logs_latency_and_tokens_but_no_prompt(caplog):
    caplog.set_level(logging.DEBUG)
    body = openai_reply(json.dumps(REPLY))
    body["usage"] = {"prompt_tokens": 11, "completion_tokens": 7}
    llm = providers.build_llm(providers.PROVIDERS["openai"], KEY, 5, answering(200, body, []))
    await llm.structured("private system", "private note text", ExplanationOut)
    assert "input_tokens=11" in caplog.text and "output_tokens=7" in caplog.text
    assert "private" not in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize("name", IDS)
async def test_key_check_is_a_free_get(name):
    provider, seen = providers.PROVIDERS[name], []
    await providers.check_key(provider, KEY, http_client=answering(200, {"data": []}, seen))
    [request] = seen
    assert request.method == "GET" and request.url.host == provider.host
    assert request.url.path.endswith("/models") and not request.content
