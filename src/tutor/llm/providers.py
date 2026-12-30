"""The model providers we can call: one table, two small wire formats.

Hosts and models are constants. Nothing a user sends becomes part of a URL. A provider's
error body can echo the API key, so no body text ever goes into an error or a log line.
"""

import asyncio
import json
import logging
import ssl
import time
from dataclasses import dataclass
from functools import cache
from typing import Any

import httpx
from pydantic import BaseModel

logger = logging.getLogger("tutor.llm")

RETRY_WAIT_S = 0.5
ANTHROPIC_VERSION = "2026-10-21"
ANTHROPIC_MAX_TOKENS = 8000  # thinking counts too; a deck of five questions needs ~3000
# All that every provider's structured output accepts. Code checks lengths and counts.
SCHEMA_KEYWORDS = ("type", "enum", "description")


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    host: str
    base: str  # path prefix on that host
    check: str  # a free GET that needs a valid key
    model: str
    effort: str | None = "low"  # reasoning effort: these are thinking models, billed by token

    def url(self, path: str) -> str:
        return f"https://{self.host}{self.base}{path}"


PROVIDERS: dict[str, Provider] = {
    p.id: p
    for p in (
        Provider("groq", "Groq", "api.groq.com", "/openai/v1", "/models", "openai/gpt-oss-120b"),
        Provider("openai", "OpenAI", "api.openai.com", "/v1", "/models", "gpt-6-luna"),
        Provider(
            "gemini",
            "Google Gemini",
            "generativelanguage.googleapis.com",
            "/v1beta/openai",
            "/models",
            "gemini-3.5-flash-lite",
        ),
        Provider(
            "anthropic",
            "Anthropic",
            "api.anthropic.com",
            "/v1",
            "/models?limit=1",
            "claude-haiku-5-5",
        ),
    )
}


class ProviderError(Exception):
    """A call that did not get an answer. `kind`: refused, quota or unavailable."""

    def __init__(self, kind: str) -> None:
        super().__init__(f"provider call failed: {kind}")
        self.kind = kind


@cache
def ssl_context() -> ssl.SSLContext:
    return httpx.create_ssl_context()  # loading the certificates once, not on every call


def new_client(timeout_s: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout_s, follow_redirects=False, verify=ssl_context())


async def pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON schema in the common subset: refs inlined, every field required."""
    root = model.model_json_schema()
    definitions = root.get("$defs", {})

    def walk(node: dict[str, Any]) -> dict[str, Any]:
        if "$ref" in node:
            return walk(definitions[node["$ref"].rsplit("/", 1)[-1]])
        out = {key: node[key] for key in SCHEMA_KEYWORDS if key in node}
        if "items" in node:
            out["items"] = walk(node["items"])
        if "properties" in node:
            out["properties"] = {name: walk(child) for name, child in node["properties"].items()}
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return walk(root)


def kind_of(response: httpx.Response) -> str:
    status = response.status_code
    # Gemini answers 400, not 401, to a key that is not valid.
    bad_gemini_key = status == 400 and (
        "API_KEY_INVALID" in response.text or "API key not valid" in response.text
    )
    if status in (401, 403) or bad_gemini_key:
        return "refused"
    return "quota" if status in (402, 429) else "unavailable"


def retry_wait(response: httpx.Response) -> float:
    try:
        asked = float(response.headers.get("retry-after", ""))
    except ValueError:
        return RETRY_WAIT_S
    return min(max(asked, 0.0), 5.0)


async def send(
    client: httpx.AsyncClient, request: httpx.Request, provider: Provider, attempts: int
) -> httpx.Response:
    """One retry at most, for a failed connection, a 429 or a 5xx."""
    for attempt in range(1, attempts + 1):
        wait = RETRY_WAIT_S
        try:
            response = await client.send(request, follow_redirects=False)
        except httpx.HTTPError as exc:
            logger.warning("llm provider=%s failed: %s", provider.id, type(exc).__name__)
            # A request that timed out waiting for the reply may still be running: not again.
            slow = isinstance(exc, httpx.TimeoutException) and not isinstance(
                exc, httpx.ConnectTimeout
            )
            if slow or attempt == attempts:
                raise ProviderError("unavailable") from None
        else:
            status = response.status_code
            if status == 200:
                return response
            logger.warning("llm provider=%s failed status=%d", provider.id, status)
            if not (status == 429 or status >= 500) or attempt == attempts:
                raise ProviderError(kind_of(response))
            wait = retry_wait(response)
        await pause(wait)
    raise ProviderError("unavailable")  # not reached: the last attempt returns or raises


def unparseable() -> ValueError:
    return ValueError("unparseable model output")


class ChatLLM:
    """OpenAI-compatible chat completions with a strict JSON schema (Groq, OpenAI, Gemini).

    Logs latency and token counts, never prompt text.
    """

    path = "/chat/completions"
    usage_keys = ("prompt_tokens", "completion_tokens")

    def __init__(
        self,
        provider: Provider,
        api_key: str,
        timeout_s: float,
        http_client: httpx.AsyncClient | None = None,
        model: str | None = None,
    ) -> None:
        self._provider = provider
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._http = http_client  # the caller's to close; otherwise one client per call
        self._model = model or provider.model

    def headers(self) -> dict[str, str]:
        return {"authorization": f"Bearer {self._api_key}"}

    def body(self, system: str, user: str, name: str, schema: dict) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": name, "strict": True, "schema": schema},
            },
        }
        # On Groq only the gpt-oss models take an effort.
        if self._provider.effort and (
            self._provider.id != "groq" or self._model.startswith("openai/gpt-oss")
        ):
            body["reasoning_effort"] = self._provider.effort
        return body

    def text(self, data: dict[str, Any]) -> str:
        """The reply, or nothing for a refusal, a cut-off or a shape we do not know."""
        choice = data["choices"][0]
        if choice["finish_reason"] != "stop" or choice["message"].get("refusal"):
            return ""
        return choice["message"]["content"] or ""

    async def structured[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T:
        started = time.perf_counter()
        # A schema with a large reply names its own, longer timeout.
        timeout_s = getattr(schema, "timeout_s", self._timeout_s)
        client = self._http or new_client(timeout_s)
        try:
            request = client.build_request(
                "POST",
                self._provider.url(self.path),
                headers=self.headers(),
                json=self.body(system, user, schema.__name__, strict_schema(schema)),
                timeout=timeout_s,
            )
            response = await send(client, request, self._provider, attempts=2)
        finally:
            if self._http is None:
                await client.aclose()
        try:
            data = response.json()
            usage = data.get("usage") or {}
            logger.info(
                "llm provider=%s latency_ms=%.0f input_tokens=%s output_tokens=%s",
                self._provider.id,
                (time.perf_counter() - started) * 1000,
                *(usage.get(key) for key in self.usage_keys),
            )
            return schema.model_validate(json.loads(self.text(data)))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            # "from None": a validation error quotes the reply, which quotes the prompt.
            raise unparseable() from None


class AnthropicLLM(ChatLLM):
    """Anthropic's Messages API with a JSON output format."""

    path = "/messages"
    usage_keys = ("input_tokens", "output_tokens")

    def headers(self) -> dict[str, str]:
        return {"x-api-key": self._api_key, "anthropic-version": ANTHROPIC_VERSION}

    def body(self, system: str, user: str, name: str, schema: dict) -> dict[str, Any]:
        config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if self._provider.effort:
            config["effort"] = self._provider.effort
        return {
            "model": self._model,
            "max_tokens": ANTHROPIC_MAX_TOKENS,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": config,
        }

    def text(self, data: dict[str, Any]) -> str:
        if data["stop_reason"] != "end_turn":  # refusal, max_tokens, schema failure...
            return ""
        texts = [block["text"] for block in data["content"] if block["type"] == "text"]
        return texts[-1] if texts else ""


def build_llm(
    provider: Provider,
    api_key: str,
    timeout_s: float,
    http_client: httpx.AsyncClient | None = None,
    model: str | None = None,
) -> ChatLLM:
    kind = AnthropicLLM if provider.id == "anthropic" else ChatLLM
    return kind(provider, api_key, timeout_s, http_client, model)


async def check_key(
    provider: Provider,
    api_key: str,
    timeout_s: float = 10.0,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Raise ProviderError unless the provider accepts this key. Lists models: costs nothing."""
    client = http_client or new_client(timeout_s)
    try:
        headers = build_llm(provider, api_key, timeout_s).headers()
        request = client.build_request("GET", provider.url(provider.check), headers=headers)
        await send(client, request, provider, attempts=1)
    finally:
        if http_client is None:
            await client.aclose()
