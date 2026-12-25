"""In-memory repository: local quick start and unit tests. Not shared between processes."""

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

from tutor.progress.scheduler import Review
from tutor.storage.base import DuplicateEventError
from tutor.storage.models import TOKEN_TTL, ApiToken, Attempt, Session, SessionStatus, User
from tutor.storage.rate_limits import KEEP, should_prune, window_start
from tutor.workflow.errors import SessionNotFound


class InMemorySessionTx:
    def __init__(self, repo: "InMemoryRepository", user_id: int, session: Session) -> None:
        self._repo = repo
        self._user_id = user_id
        self.session = session

    async def get_attempt(self, event_id: UUID) -> Attempt | None:
        return await self._repo.get_attempt(event_id)

    async def get_review(self, skill: str) -> Review | None:
        return await self._repo.get_review(self._user_id, skill)

    async def hit(self, bucket: str, limit: int, window_s: int, now: datetime) -> bool:
        return await self._repo.hit(self._user_id, bucket, limit, window_s, now)

    async def save_session(self, session: Session) -> None:
        self._repo._sessions[session.id] = (self._user_id, session)
        self.session = session

    async def commit_graded(self, attempt: Attempt, session: Session, review: Review) -> None:
        """Store all three together. No `await` inside, so it is atomic on one event loop."""
        repo = self._repo
        if attempt.event_id in repo._attempts:
            raise DuplicateEventError(str(attempt.event_id))
        repo._attempts[attempt.event_id] = (self._user_id, attempt)
        repo._sessions[session.id] = (self._user_id, session)
        repo._reviews[(self._user_id, review.skill)] = review
        self.session = session


class InMemoryRepository:
    def __init__(self) -> None:
        self._sessions: dict[UUID, tuple[int, Session]] = {}
        self._attempts: dict[UUID, tuple[int, Attempt]] = {}
        self._reviews: dict[tuple[int, str], Review] = {}
        self._users: dict[int, User] = {}
        self._github_ids: dict[int, int] = {}
        self._tokens: dict[bytes, tuple[int, ApiToken]] = {}
        self._next_token_id = 1
        self._hits: dict[tuple[int, str, datetime], int] = {}
        self._locks: defaultdict[UUID, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def save_session(self, user_id: int, session: Session) -> None:
        self._sessions[session.id] = (user_id, session)

    async def get_session(self, user_id: int, session_id: UUID) -> Session | None:
        owner, session = self._sessions.get(session_id, (None, None))
        return session if owner == user_id else None

    @asynccontextmanager
    async def locked_session(
        self, user_id: int, session_id: UUID
    ) -> AsyncIterator[InMemorySessionTx]:
        # Look up first so unknown ids never allocate a lock.
        if await self.get_session(user_id, session_id) is None:
            raise SessionNotFound
        async with self._locks[session_id]:
            session = await self.get_session(user_id, session_id)
            if session is None:
                raise SessionNotFound
            yield InMemorySessionTx(self, user_id, session)

    async def get_attempt(self, event_id: UUID) -> Attempt | None:
        _, attempt = self._attempts.get(event_id, (None, None))
        return attempt

    async def list_attempts(self, user_id: int) -> list[Attempt]:
        return [a for owner, a in self._attempts.values() if owner == user_id]

    async def count_open_sessions(self, user_id: int, since: datetime) -> int:
        return sum(
            owner == user_id and s.status is SessionStatus.AWAITING_ANSWER and s.created_at > since
            for owner, s in self._sessions.values()
        )

    async def hit(
        self, user_id: int, bucket: str, limit: int, window_s: int, now: datetime
    ) -> bool:
        """A refused hit is not counted, matching a Postgres transaction that rolls back."""
        key = (user_id, bucket, window_start(now, window_s))
        if self._hits.get(key, 0) >= limit:
            return False
        self._hits[key] = self._hits.get(key, 0) + 1
        if should_prune():
            self._hits = {k: n for k, n in self._hits.items() if k[2] >= now - KEEP}
        return True

    async def get_review(self, user_id: int, skill: str) -> Review | None:
        return self._reviews.get((user_id, skill))

    async def due_reviews(self, user_id: int, now: datetime) -> list[Review]:
        due = (r for (owner, _), r in self._reviews.items() if owner == user_id and r.due_at <= now)
        return sorted(due, key=lambda r: r.due_at)

    async def list_reviews(self, user_id: int) -> list[Review]:
        mine = (r for (owner, _), r in self._reviews.items() if owner == user_id)
        return sorted(mine, key=lambda r: r.due_at)

    async def upsert_github_user(self, github_id: int, login: str) -> int:
        user_id = self._github_ids.setdefault(github_id, len(self._github_ids) + 1)
        known = self._users.get(user_id)
        self._users[user_id] = replace(known, login=login) if known else User(user_id, login)
        return user_id

    async def get_user(self, user_id: int) -> User | None:
        return self._users.get(user_id)

    async def bump_session_version(self, user_id: int) -> None:
        user = self._users[user_id]
        self._users[user_id] = replace(user, session_version=user.session_version + 1)

    async def create_api_token(
        self, user_id: int, name: str, token_hash: bytes, expires_at: datetime | None = None
    ) -> None:
        now = datetime.now(UTC)
        token = ApiToken(self._next_token_id, name, now, None, expires_at or now + TOKEN_TTL)
        self._next_token_id += 1
        self._tokens[token_hash] = (user_id, token)

    async def user_for_token(self, token_hash: bytes) -> User | None:
        found = self._tokens.get(token_hash)
        if found is None or found[1].expires_at <= datetime.now(UTC):
            return None
        user_id, token = found
        self._tokens[token_hash] = (user_id, replace(token, last_used_at=datetime.now(UTC)))
        return self._users.get(user_id)

    async def list_api_tokens(self, user_id: int) -> list[ApiToken]:
        return [t for owner, t in self._tokens.values() if owner == user_id]

    async def delete_api_token(self, user_id: int, token_id: int) -> bool:
        for token_hash, (owner, token) in self._tokens.items():
            if owner == user_id and token.id == token_id:
                del self._tokens[token_hash]
                return True
        return False
