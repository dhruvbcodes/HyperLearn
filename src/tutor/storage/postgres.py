"""Postgres repository. All values go through query parameters, never string formatting."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from tutor.progress.scheduler import Review
from tutor.storage.base import DuplicateEventError
from tutor.storage.models import Attempt, Session, SessionStatus, User
from tutor.workflow.errors import SessionNotFound

Row = dict[str, Any]
Conn = AsyncConnection[Row]

# Column lists are module constants, never user input.
SESSION_COLUMNS = "id, skill, question_id, question_version, status, hint_event_ids, created_at"
ATTEMPT_COLUMNS = (
    "event_id, session_id, question_id, question_version, skill, correct, feedback, "
    "hints_used, created_at, details"
)


def to_session(row: Row) -> Session:
    return Session(
        id=row["id"],
        skill=row["skill"],
        question_id=row["question_id"],
        question_version=row["question_version"],
        created_at=row["created_at"],
        status=SessionStatus(row["status"]),
        hint_event_ids=tuple(row["hint_event_ids"]),
    )


async def fetch_attempt(conn: Conn, event_id: UUID) -> Attempt | None:
    cur = await conn.execute(
        f"SELECT {ATTEMPT_COLUMNS} FROM attempts WHERE event_id = %s",  # noqa: S608
        (event_id,),
    )
    row = await cur.fetchone()
    return Attempt(**row) if row else None


async def fetch_review(conn: Conn, user_id: int, skill: str) -> Review | None:
    cur = await conn.execute(
        "SELECT skill, interval_days, due_at FROM reviews WHERE user_id = %s AND skill = %s",
        (user_id, skill),
    )
    row = await cur.fetchone()
    return Review(**row) if row else None


async def count_attempts(conn: Conn, user_id: int, since: datetime) -> int:
    cur = await conn.execute(
        "SELECT count(*) AS n FROM attempts WHERE user_id = %s AND created_at >= %s",
        (user_id, since),
    )
    row = await cur.fetchone()
    return row["n"] if row else 0


class PgSessionTx:
    """Bound to one connection and one open transaction, with the session row locked."""

    def __init__(self, conn: Conn, user_id: int, session: Session) -> None:
        self._conn = conn
        self._user_id = user_id
        self.session = session

    async def get_attempt(self, event_id: UUID) -> Attempt | None:
        return await fetch_attempt(self._conn, event_id)

    async def get_review(self, skill: str) -> Review | None:
        return await fetch_review(self._conn, self._user_id, skill)

    async def count_recent_attempts(self, since: datetime) -> int:
        return await count_attempts(self._conn, self._user_id, since)

    async def save_session(self, session: Session) -> None:
        await self._conn.execute(
            "UPDATE sessions SET status = %s, hint_event_ids = %s::uuid[] "
            "WHERE id = %s AND user_id = %s",
            (session.status.value, list(session.hint_event_ids), session.id, self._user_id),
        )
        self.session = session

    async def commit_graded(self, attempt: Attempt, session: Session, review: Review) -> None:
        """The surrounding transaction commits all three writes together."""
        try:
            await self._conn.execute(
                "INSERT INTO attempts (event_id, session_id, user_id, question_id, "
                "question_version, skill, correct, feedback, hints_used, created_at, details) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    attempt.event_id,
                    attempt.session_id,
                    self._user_id,
                    attempt.question_id,
                    attempt.question_version,
                    attempt.skill,
                    attempt.correct,
                    attempt.feedback,
                    attempt.hints_used,
                    attempt.created_at,
                    Jsonb(attempt.details) if attempt.details is not None else None,
                ),
            )
        except psycopg.errors.UniqueViolation as exc:
            raise DuplicateEventError(str(attempt.event_id)) from exc
        await self.save_session(session)
        await self._conn.execute(
            "INSERT INTO reviews (user_id, skill, interval_days, due_at) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (user_id, skill) DO UPDATE "
            "SET interval_days = EXCLUDED.interval_days, due_at = EXCLUDED.due_at",
            (self._user_id, review.skill, review.interval_days, review.due_at),
        )


class PostgresRepository:
    def __init__(self, url: str) -> None:
        self._pool = AsyncConnectionPool[Conn](
            url,
            min_size=0,
            max_size=4,
            # Poolers in transaction mode (Neon) cannot hold prepared statements.
            kwargs={"prepare_threshold": None, "autocommit": False, "row_factory": dict_row},
            check=AsyncConnectionPool.check_connection,
            open=False,
        )

    async def open(self) -> None:
        await self._pool.open()  # no-op when already open

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def _conn(self) -> AsyncIterator[Conn]:
        """A transaction: commits on clean exit, rolls back on error."""
        await self.open()  # also covers hosts that skip the ASGI lifespan
        async with self._pool.connection() as conn:
            yield conn

    def connection(self) -> AbstractAsyncContextManager[Conn]:
        """Public accessor for sibling repositories: one pooled connection, one transaction."""
        return self._conn()

    async def save_session(self, user_id: int, session: Session) -> None:
        async with self._conn() as conn:
            await conn.execute(
                "INSERT INTO sessions (id, user_id, skill, question_id, question_version, "
                "status, hint_event_ids, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::uuid[], %s)",
                (
                    session.id,
                    user_id,
                    session.skill,
                    session.question_id,
                    session.question_version,
                    session.status.value,
                    list(session.hint_event_ids),
                    session.created_at,
                ),
            )

    async def get_session(self, user_id: int, session_id: UUID) -> Session | None:
        async with self._conn() as conn:
            cur = await conn.execute(
                f"SELECT {SESSION_COLUMNS} FROM sessions WHERE id = %s AND user_id = %s",  # noqa: S608
                (session_id, user_id),
            )
            row = await cur.fetchone()
        return to_session(row) if row else None

    @asynccontextmanager
    async def locked_session(self, user_id: int, session_id: UUID) -> AsyncIterator[PgSessionTx]:
        async with self._conn() as conn:
            cur = await conn.execute(
                f"SELECT {SESSION_COLUMNS} FROM sessions "  # noqa: S608
                "WHERE id = %s AND user_id = %s FOR UPDATE",
                (session_id, user_id),
            )
            row = await cur.fetchone()
            if row is None:
                raise SessionNotFound
            yield PgSessionTx(conn, user_id, to_session(row))

    async def get_attempt(self, event_id: UUID) -> Attempt | None:
        async with self._conn() as conn:
            return await fetch_attempt(conn, event_id)

    async def list_attempts(self, user_id: int) -> list[Attempt]:
        async with self._conn() as conn:
            cur = await conn.execute(
                f"SELECT {ATTEMPT_COLUMNS} FROM attempts WHERE user_id = %s",  # noqa: S608
                (user_id,),
            )
            return [Attempt(**row) for row in await cur.fetchall()]

    async def count_recent_attempts(self, user_id: int, since: datetime) -> int:
        async with self._conn() as conn:
            return await count_attempts(conn, user_id, since)

    async def get_review(self, user_id: int, skill: str) -> Review | None:
        async with self._conn() as conn:
            return await fetch_review(conn, user_id, skill)

    async def due_reviews(self, user_id: int, now: datetime) -> list[Review]:
        async with self._conn() as conn:
            cur = await conn.execute(
                "SELECT skill, interval_days, due_at FROM reviews "
                "WHERE user_id = %s AND due_at <= %s ORDER BY due_at",
                (user_id, now),
            )
            return [Review(**row) for row in await cur.fetchall()]

    async def upsert_github_user(self, github_id: int, login: str) -> int:
        async with self._conn() as conn:
            cur = await conn.execute(
                "INSERT INTO users (github_id, login) VALUES (%s, %s) "
                "ON CONFLICT (github_id) DO UPDATE SET login = EXCLUDED.login RETURNING id",
                (github_id, login),
            )
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("user upsert returned no row")
        return row["id"]

    async def get_user(self, user_id: int) -> User | None:
        async with self._conn() as conn:
            cur = await conn.execute("SELECT id, login FROM users WHERE id = %s", (user_id,))
            row = await cur.fetchone()
        return User(**row) if row else None

    async def create_api_token(self, user_id: int, name: str, token_hash: bytes) -> None:
        async with self._conn() as conn:
            await conn.execute(
                "INSERT INTO api_tokens (user_id, name, token_hash) VALUES (%s, %s, %s)",
                (user_id, name, token_hash),
            )

    async def user_for_token(self, token_hash: bytes) -> User | None:
        async with self._conn() as conn:
            cur = await conn.execute(
                "WITH t AS (UPDATE api_tokens SET last_used_at = now() "
                "WHERE token_hash = %s RETURNING user_id) "
                "SELECT u.id, u.login FROM users u JOIN t ON t.user_id = u.id",
                (token_hash,),
            )
            row = await cur.fetchone()
        return User(**row) if row else None
