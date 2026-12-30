"""Read-only MCP server for question lookup, mounted into the app at /mcp.

One tool, public metadata only. Reference answers, hints, datasets and learner data
never reach this module's output: it returns `Question.public()` and nothing else.
"""

import asyncio
import logging
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from tutor.api.auth import TOKEN_PREFIX, hash_token
from tutor.questions.store import CatalogStore
from tutor.storage.base import Repository

log = logging.getLogger("tutor.mcp")

MAX_TOPIC_CHARS = 64
MAX_LIMIT = 20
DEFAULT_LIMIT = 5


def build_mcp_server(store: CatalogStore) -> MCPServer:
    server = MCPServer("hyperlearn-questions")

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def find_questions(
        topic: str, difficulty: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> list[dict[str, Any]]:
        """Find practice questions by topic, optionally by difficulty (easy, medium, hard).

        Returns public metadata and provenance only: id, version, topic, skill, difficulty,
        prompt, grader_type, criteria, source_url, license. At most 20 questions.
        """
        if not 0 < len(topic) <= MAX_TOPIC_CHARS:
            raise ValueError(f"topic must be 1 to {MAX_TOPIC_CHARS} characters")
        await store.refresh_if_stale()
        matches = [
            q
            for q in store.current.all()
            if q.topic == topic and (difficulty is None or q.difficulty == difficulty)
        ]
        return [
            q.public().model_dump(mode="json", exclude={"source_note"})  # catalog only here
            for q in matches[: clamp(limit)]
        ]

    return server


def clamp(limit: int) -> int:
    return max(1, min(limit, MAX_LIMIT))


class McpGateway:
    """ASGI app: bearer-token check, then the stateless Streamable HTTP transport.

    The transport needs its session manager running. Hosts that skip the ASGI lifespan
    (serverless) never start it, so the first request does: a background task owns the
    manager, and `close` stops it. A manager runs once, so a dead one is rebuilt.
    """

    def __init__(self, store: CatalogStore, repo: Repository) -> None:
        self._store = store
        self._repo = repo
        self._manager: Any = None
        self._runner: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not await self._authorised(scope):
            response = JSONResponse({"detail": "Unauthorized"}, 401)
            response.headers["WWW-Authenticate"] = "Bearer"
            await response(scope, receive, send)
            return
        manager = await self._running_manager()
        await manager.handle_request(scope, receive, send)

    async def _authorised(self, scope: Scope) -> bool:
        headers = dict(scope["headers"])
        scheme, _, token = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
        if scheme.lower() != "bearer" or not token.startswith(TOKEN_PREFIX):
            return False
        return await self._repo.user_for_token(hash_token(token)) is not None

    async def _running_manager(self) -> Any:
        async with self._lock:
            if self._runner is None or self._runner.done():
                self._manager = await self._start()
            return self._manager

    async def _start(self) -> Any:
        server = build_mcp_server(self._store)
        # Stateless + JSON replies: serverless instances share nothing, so no session may be
        # remembered. Host checks are the app's own TrustedHostMiddleware, not the SDK's
        # localhost-only default.
        server.streamable_http_app(
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        manager = server.session_manager
        ready = asyncio.Event()
        self._stop = asyncio.Event()

        async def run() -> None:
            async with manager.run():
                ready.set()
                await self._stop.wait()

        self._runner = asyncio.create_task(run())
        waiter = asyncio.create_task(ready.wait())
        await asyncio.wait({self._runner, waiter}, return_when=asyncio.FIRST_COMPLETED)
        waiter.cancel()
        if self._runner.done():
            self._runner.result()  # startup failed: raise why
        return manager

    async def close(self) -> None:
        self._stop.set()
        if self._runner is not None:
            await asyncio.gather(self._runner, return_exceptions=True)
