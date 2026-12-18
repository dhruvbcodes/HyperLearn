"""Session rules. Code owns transitions, attempt counts and progress."""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from tutor.grading.models import Verdict
from tutor.progress.scheduler import next_review
from tutor.questions.catalog import Catalog, Question
from tutor.storage.memory import InMemoryRepository
from tutor.storage.models import Attempt, Session, SessionStatus
from tutor.workflow.errors import (
    EventConflict,
    SessionClosed,
    SessionNotFound,
    StaleQuestion,
    UnknownSkill,
)


class Grader(Protocol):
    async def grade(self, question: Question, sql: str) -> Verdict: ...


@dataclass(frozen=True)
class HintResult:
    session: Session
    hint: str


def utc_now() -> datetime:
    return datetime.now(UTC)


class SessionService:
    def __init__(
        self,
        catalog: Catalog,
        repo: InMemoryRepository,
        grader: Grader,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.catalog = catalog
        self.repo = repo
        self.grader = grader
        self.clock = clock
        # One lock per session: grading awaits, so checks and writes must not interleave.
        self._locks: defaultdict[UUID, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def get(self, session_id: UUID) -> Session:
        session = await self.repo.get_session(session_id)
        if session is None:
            raise SessionNotFound
        return session

    async def start(self, skill: str | None = None) -> Session:
        """Create and save a session.

        - No skill given: use the most overdue review's skill, else the catalog's first.
        - Unknown skill: raise UnknownSkill.
        - Prefer a question of that skill that has never been attempted. If all have
          been, reuse the one attempted longest ago.
        """
        if skill is None:
            skill = await self._default_skill()
        if skill not in self.catalog.skills():
            raise UnknownSkill
        question = await self._pick_question(skill)
        session = Session(uuid4(), skill, question.id, question.version, self.clock())
        await self.repo.save_session(session)
        return session

    async def _default_skill(self) -> str:
        due = await self.repo.due_reviews(self.clock())
        return due[0].skill if due else self.catalog.skills()[0]

    async def _pick_question(self, skill: str) -> Question:
        """Never-attempted question first, else the one attempted longest ago."""
        last_attempt: dict[str, datetime] = {}
        for attempt in await self.repo.list_attempts():
            last_attempt[attempt.question_id] = max(
                attempt.created_at, last_attempt.get(attempt.question_id, attempt.created_at)
            )
        questions = self.catalog.by_skill(skill)
        fresh = [q for q in questions if q.id not in last_attempt]
        return fresh[0] if fresh else min(questions, key=lambda q: last_attempt[q.id])

    def _check_question(self, session: Session, question_id: str, question_version: int) -> None:
        if (session.question_id, session.question_version) != (question_id, question_version):
            raise StaleQuestion

    async def use_hint(
        self, session_id: UUID, event_id: UUID, question_id: str, question_version: int
    ) -> HintResult:
        """Reveal the next hint (repeat the last one when they run out).

        Replaying an event_id returns the same hint and counts nothing extra.
        """
        await self.get(session_id)  # unknown ids must not allocate a lock
        async with self._locks[session_id]:
            session = await self.get(session_id)
            question = self.catalog.get(session.question_id)
            if event_id in session.hint_event_ids:
                return HintResult(session, self._hint_text(question, session, event_id))
            self._check_question(session, question_id, question_version)
            if session.status is SessionStatus.COMPLETED:
                raise SessionClosed
            session = replace(session, hint_event_ids=(*session.hint_event_ids, event_id))
            await self.repo.save_session(session)
            return HintResult(session, self._hint_text(question, session, event_id))

    @staticmethod
    def _hint_text(question: Question, session: Session, event_id: UUID) -> str:
        position = session.hint_event_ids.index(event_id)
        return question.hints[min(position, len(question.hints) - 1)]

    async def submit_answer(
        self,
        session_id: UUID,
        event_id: UUID,
        question_id: str,
        question_version: int,
        sql: str,
    ) -> Attempt:
        """Grade once, then record attempt, completed session and next review together.

        - Replayed event_id for this session: return the stored attempt, don't regrade.
        - event_id used by another session: EventConflict.
        - Wrong question or version: StaleQuestion. Completed session: SessionClosed.
        - Two identical requests arriving at the same moment must still grade once.
          (What changes between your check and your write while you are awaiting?)
        """
        await self.get(session_id)  # unknown ids must not allocate a lock
        async with self._locks[session_id]:
            session = await self.get(session_id)
            stored = await self.repo.get_attempt(event_id)
            if stored is not None:
                if stored.session_id != session_id:
                    raise EventConflict
                return stored
            self._check_question(session, question_id, question_version)
            if session.status is SessionStatus.COMPLETED:
                raise SessionClosed
            return await self._grade_and_commit(session, event_id, sql)

    async def _grade_and_commit(self, session: Session, event_id: UUID, sql: str) -> Attempt:
        question = self.catalog.get(session.question_id)
        verdict = await self.grader.grade(question, sql)
        now = self.clock()
        attempt = Attempt(
            event_id=event_id,
            session_id=session.id,
            question_id=question.id,
            question_version=question.version,
            skill=session.skill,
            correct=verdict.correct,
            feedback=verdict.feedback,
            hints_used=session.hints_used,
            created_at=now,
        )
        review = next_review(
            session.skill,
            await self.repo.get_review(session.skill),
            correct=verdict.correct,
            hints_used=session.hints_used,
            now=now,
        )
        completed = replace(session, status=SessionStatus.COMPLETED)
        await self.repo.commit_graded(attempt, completed, review)
        return attempt
