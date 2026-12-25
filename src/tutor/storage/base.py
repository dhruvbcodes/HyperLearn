"""Storage contract. Every read and write is scoped to one user."""

from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol
from uuid import UUID

from tutor.progress.scheduler import Review
from tutor.storage.models import ApiToken, Attempt, Session, User


class DuplicateEventError(Exception):
    pass


class SessionTx(Protocol):
    """Work done while one session row is locked."""

    session: Session

    async def get_attempt(self, event_id: UUID) -> Attempt | None: ...
    async def get_review(self, skill: str) -> Review | None: ...
    async def hit(self, bucket: str, limit: int, window_s: int, now: datetime) -> bool: ...
    async def save_session(self, session: Session) -> None: ...
    async def commit_graded(self, attempt: Attempt, session: Session, review: Review) -> None: ...


class Repository(Protocol):
    async def save_session(self, user_id: int, session: Session) -> None: ...
    async def get_session(self, user_id: int, session_id: UUID) -> Session | None: ...

    def locked_session(
        self, user_id: int, session_id: UUID
    ) -> AbstractAsyncContextManager[SessionTx]:
        """Serialise work on one session. Raises SessionNotFound if missing or not theirs."""
        ...

    async def get_attempt(self, event_id: UUID) -> Attempt | None:
        """Global lookup, so an event ID reused by another user is detected."""
        ...

    async def list_attempts(self, user_id: int) -> list[Attempt]: ...
    async def count_open_sessions(self, user_id: int, since: datetime) -> int:
        """Unanswered sessions created after `since`."""
        ...

    async def hit(
        self, user_id: int, bucket: str, limit: int, window_s: int, now: datetime
    ) -> bool:
        """Count one use of a fixed-window bucket. True while the count is within `limit`.

        `user_id` 0 is the shared bucket for global budgets.
        """
        ...

    async def get_review(self, user_id: int, skill: str) -> Review | None: ...
    async def due_reviews(self, user_id: int, now: datetime) -> list[Review]: ...
    async def list_reviews(self, user_id: int) -> list[Review]:
        """Every review of this user, due or not, soonest first."""
        ...

    async def upsert_github_user(self, github_id: int, login: str) -> int: ...
    async def get_user(self, user_id: int) -> User | None: ...
    async def bump_session_version(self, user_id: int) -> None: ...
    async def create_api_token(
        self, user_id: int, name: str, token_hash: bytes, expires_at: datetime | None = None
    ) -> None:
        """`expires_at` defaults to TOKEN_TTL from now."""
        ...

    async def user_for_token(self, token_hash: bytes) -> User | None:
        """Also records last use. An expired token finds no one."""
        ...

    async def list_api_tokens(self, user_id: int) -> list[ApiToken]: ...
    async def delete_api_token(self, user_id: int, token_id: int) -> bool:
        """False when the token does not exist or belongs to someone else."""
        ...
