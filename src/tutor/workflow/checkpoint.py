"""Where graph checkpoints live. Postgres in production, memory for tests and quick start."""

import asyncio
from typing import Protocol

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool


class Checkpointers(Protocol):
    async def saver(self) -> BaseCheckpointSaver: ...
    async def close(self) -> None: ...


class MemoryCheckpointers:
    def __init__(self, saver: BaseCheckpointSaver | None = None) -> None:
        self._saver = saver or InMemorySaver()

    async def saver(self) -> BaseCheckpointSaver:
        return self._saver

    async def close(self) -> None:
        return None


class PostgresCheckpointers:
    """A small pool of its own, so checkpoint writes never compete with the repository pool.

    The saver needs a running loop, so it is made on first use. That also covers hosts
    that skip the ASGI lifespan.
    """

    def __init__(self, url: str) -> None:
        self._pool = AsyncConnectionPool[AsyncConnection[DictRow]](
            url,
            min_size=0,
            max_size=2,
            # autocommit: the saver manages its own writes. No prepared statements:
            # poolers in transaction mode (Neon) cannot hold them.
            kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
            check=AsyncConnectionPool.check_connection,
            open=False,
        )
        self._saver: AsyncPostgresSaver | None = None
        self._lock = asyncio.Lock()

    async def saver(self) -> BaseCheckpointSaver:
        async with self._lock:
            if self._saver is None:
                await self._pool.open()
                self._saver = AsyncPostgresSaver(self._pool)
            return self._saver

    async def close(self) -> None:
        await self._pool.close()
