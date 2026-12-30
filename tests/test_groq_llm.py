"""What we send to Groq, checked against a fake HTTP server: no key, no network."""

import json

import httpx
import pytest

from tutor.config import Settings
from tutor.decks.generate import GeneratedDeck
from tutor.grading.rubric import RubricJudgement
from tutor.llm.explain import ExplanationOut
from tutor.llm.providers import PROVIDERS, build_llm

# https://console.groq.com/docs/deprecations: shut down for free accounts on 2026-08-16.
RETIRED = {"llama-3.3-70b-versatile", "llama-3.1-8b-instant"}
FREE_CALLS_A_DAY = 100


def fake_groq(content: str, seen: list[dict]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        message = {"role": "assistant", "content": content}
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def groq(model: str, client: httpx.AsyncClient):
    return build_llm(PROVIDERS["groq"], "key", 5, client, model=model)


def objects(node: object):
    if isinstance(node, dict):
        if node.get("type") == "object":
            yield node
        for value in node.values():
            yield from objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from objects(value)


def test_defaults_fit_the_free_tier():
    fields = Settings.model_fields
    assert fields["groq_model"].default not in RETIRED
    assert fields["llm_daily_calls"].default < FREE_CALLS_A_DAY


@pytest.mark.parametrize(
    ("schema", "reply"),
    [
        (ExplanationOut, {"answer": "a", "grounded": True, "cited_ids": [1]}),
        (
            RubricJudgement,
            {
                "judgements": [
                    {"criterion_id": "c", "rating": "met", "evidence": "e", "feedback": "f"}
                ]
            },
        ),
        (
            GeneratedDeck,
            {
                "questions": [
                    {
                        "note_id": 1,
                        "source_quote": "q",
                        "prompt": "p",
                        "hints": ["h"],
                        "criteria": [{"description": "d", "critical": True}],
                        "reference_answer": "r",
                        "difficulty": "easy",
                    }
                ]
            },
        ),
    ],
)
async def test_sends_a_strict_schema_and_parses_the_reply(schema, reply):
    seen: list[dict] = []
    client = fake_groq(json.dumps(reply), seen)
    model = Settings.model_fields["groq_model"].default
    out = await groq(model, client).structured("s", "u", schema)

    assert out == schema.model_validate(reply)
    [body] = seen
    assert body["model"] == model
    assert body["reasoning_effort"] == "low"
    wire = body["response_format"]["json_schema"]
    assert wire["strict"] is True
    found = list(objects(wire["schema"]))
    assert found
    for item in found:  # strict mode refuses the request otherwise
        assert item["additionalProperties"] is False
        assert set(item["required"]) == set(item["properties"])


async def test_a_reply_that_is_not_the_schema_raises():
    client = fake_groq("not json", [])
    with pytest.raises(ValueError, match="unparseable"):
        await groq("openai/gpt-oss-120b", client).structured("s", "u", ExplanationOut)


async def test_generation_gets_a_longer_timeout_than_explaining():
    waits: list[float] = []
    reply = {ExplanationOut: {"answer": "a", "grounded": False, "cited_ids": []}}
    reply[GeneratedDeck] = {"questions": []}

    for schema, content in reply.items():
        client = fake_groq(json.dumps(content), [])
        handler = client._transport.handler

        def record(request, handler=handler):
            waits.append(request.extensions["timeout"]["read"])
            return handler(request)

        client._transport = httpx.MockTransport(record)
        await groq("m", client).structured("s", "u", schema)

    assert waits == [5, 45]
