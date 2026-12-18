"""Question candidates fetched from the MCP server over Streamable HTTP."""

import asyncio
from collections.abc import Callable
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from tutor.questions.mcp_server import MAX_LIMIT

TOOL = "find_questions"

HttpFactory = Callable[[dict[str, str]], httpx2.AsyncClient]


def default_http(headers: dict[str, str]) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(headers=headers)


class McpQuestionSource:
    """Asks the server's `find_questions` for a topic, then keeps the skill's ids.

    Only the topic and a limit are sent, never a learner's notes or answers. Any failure
    (network, auth, timeout, bad reply) raises, for `FallbackQuestionSource` to absorb.
    """

    def __init__(
        self,
        url: str,
        token: str,
        timeout_s: float = 3.0,
        http_factory: HttpFactory = default_http,
    ) -> None:
        self._url = url
        self._headers = {"Authorization": f"Bearer {token}"}
        self._timeout_s = timeout_s
        self._http_factory = http_factory

    async def candidates(self, topic: str, skill: str) -> list[str]:
        async with asyncio.timeout(self._timeout_s):
            found = await self._find(topic)
        return [item["id"] for item in found if item.get("skill") == skill]

    async def _find(self, topic: str) -> list[dict[str, Any]]:
        async with self._http_factory(self._headers) as http:
            transport = streamable_http_client(self._url, http_client=http)
            async with Client(transport) as client:
                result = await client.call_tool(TOOL, {"topic": topic, "limit": MAX_LIMIT})
        if result.is_error or result.structured_content is None:
            raise RuntimeError("question lookup failed")
        items = result.structured_content["result"]
        if not isinstance(items, list):
            raise TypeError("unexpected question lookup reply")
        return items
