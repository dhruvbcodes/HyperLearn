"""Learner events and what the workflow reports back for them."""

from dataclasses import asdict, dataclass
from typing import Any, Literal
from uuid import UUID

from tutor.storage.models import Session
from tutor.workflow.sessions import SessionService

EventType = Literal["hint", "answer"]


@dataclass(frozen=True)
class Event:
    event_id: UUID
    type: EventType
    question_id: str
    question_version: int
    answer: str | None = None  # SQL text or free-text answer, passed through unchanged

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe form, the only shape that is stored in graph state."""
        return asdict(self) | {"event_id": str(self.event_id)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Event":
        data = {
            ("answer" if key == "sql" else key): value for key, value in data.items()
        }  # pre-rename checkpoints
        return cls(**(data | {"event_id": UUID(data["event_id"])}))


@dataclass(frozen=True)
class EventOutcome:
    session: Session
    hint: str | None = None
    hint_level: int | None = None
    hints_total: int | None = None
    correct: bool | None = None
    feedback: str | None = None
    details: dict[str, Any] | None = None


async def run_event(
    service: SessionService, user_id: int, session_id: UUID, event: Event
) -> dict[str, Any]:
    """Apply one event through the service. Idempotent by event_id, so safe to re-run.

    Returns a JSON-safe result that always names its event_id.
    """
    ids = (user_id, session_id, event.event_id, event.question_id, event.question_version)
    if event.type == "hint":
        shown = await service.use_hint(*ids)
        return {
            "event_id": str(event.event_id),
            "hint": shown.hint,
            "hints_used": shown.session.hints_used,
            "hint_level": shown.level,
            "hints_total": shown.total,
        }
    attempt = await service.submit_answer(*ids, event.answer or "")
    return {
        "event_id": str(event.event_id),
        "correct": attempt.correct,
        "feedback": attempt.feedback,
        "details": attempt.details,
    }


def outcome_from(session: Session, result: dict[str, Any]) -> EventOutcome:
    fields = ("hint", "hint_level", "hints_total", "correct", "feedback", "details")
    return EventOutcome(session, **{name: result.get(name) for name in fields})
