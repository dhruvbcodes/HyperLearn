"""In-memory storage for Milestone 1. Postgres replaces it behind the same methods."""

from datetime import datetime
from uuid import UUID

from tutor.progress.scheduler import Review
from tutor.storage.models import Attempt, Session


class DuplicateEventError(Exception):
    pass


class InMemoryRepository:
    def __init__(self) -> None:
        self._sessions: dict[UUID, Session] = {}
        self._attempts: dict[UUID, Attempt] = {}
        self._reviews: dict[str, Review] = {}

    async def save_session(self, session: Session) -> None:
        self._sessions[session.id] = session

    async def get_session(self, session_id: UUID) -> Session | None:
        return self._sessions.get(session_id)

    async def get_attempt(self, event_id: UUID) -> Attempt | None:
        return self._attempts.get(event_id)

    async def list_attempts(self) -> list[Attempt]:
        return list(self._attempts.values())

    async def commit_graded(self, attempt: Attempt, session: Session, review: Review) -> None:
        """Store all three together. No `await` inside, so it is atomic on one event loop."""
        if attempt.event_id in self._attempts:
            raise DuplicateEventError(str(attempt.event_id))
        self._attempts[attempt.event_id] = attempt
        self._sessions[session.id] = session
        self._reviews[review.skill] = review

    async def get_review(self, skill: str) -> Review | None:
        return self._reviews.get(skill)

    async def due_reviews(self, now: datetime) -> list[Review]:
        due = (r for r in self._reviews.values() if r.due_at <= now)
        return sorted(due, key=lambda r: r.due_at)
