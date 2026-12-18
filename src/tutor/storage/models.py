from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID


class SessionStatus(StrEnum):
    AWAITING_ANSWER = "awaiting_answer"
    COMPLETED = "completed"


@dataclass(frozen=True)
class User:
    id: int
    login: str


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
