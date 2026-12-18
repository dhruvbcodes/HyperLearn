from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID


class SessionStatus(StrEnum):
    AWAITING_ANSWER = "awaiting_answer"
    COMPLETED = "completed"


TOKEN_TTL = timedelta(days=90)


@dataclass(frozen=True)
class User:
    id: int
    login: str
    session_version: int = 1  # bumped to sign out every browser session


@dataclass(frozen=True)
class ApiToken:
    """Listing view of a token. The hash is never exposed."""

    id: int
    name: str
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime


@dataclass(frozen=True)
class Session:
    id: UUID
    skill: str
    question_id: str
    question_version: int
    created_at: datetime
    status: SessionStatus = SessionStatus.AWAITING_ANSWER
    hint_event_ids: tuple[UUID, ...] = ()

    @property
    def hints_used(self) -> int:
        return len(self.hint_event_ids)


@dataclass(frozen=True)
class Attempt:
    event_id: UUID
    session_id: UUID
    question_id: str
    question_version: int
    skill: str
    correct: bool
    feedback: str
    hints_used: int
    created_at: datetime
    details: dict[str, Any] | None = None
