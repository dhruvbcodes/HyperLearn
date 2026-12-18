"""Session rules. Code owns transitions, attempt counts and progress."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from tutor.grading.models import Verdict
from tutor.progress.scheduler import next_review
from tutor.questions.catalog import Catalog, Question
from tutor.questions.sources.base import LocalQuestionSource, QuestionSource
from tutor.questions.store import CatalogStore
from tutor.storage.base import DuplicateEventError, Repository, SessionTx
from tutor.storage.models import Attempt, Session, SessionStatus
from tutor.workflow.errors import (
    EventConflict,
    RateLimited,
    SessionClosed,
    SessionNotFound,
    StaleQuestion,
    UnknownSkill,
)


class Grader(Protocol):
    async def grade(self, question: Question, answer: str) -> Verdict: ...


@dataclass(frozen=True)
class HintResult:
    session: Session
    hint: str
    level: int  # 1-based: 1 is the gentlest nudge
    total: int


def utc_now() -> datetime:
    return datetime.now(UTC)


class SessionService:
    def __init__(
        self,
        catalog: Catalog | CatalogStore,
        repo: Repository,
        grader: Grader,
        clock: Callable[[], datetime] = utc_now,
        answers_per_minute: int = 10,
        source: QuestionSource | None = None,
    ) -> None:
        self.store = catalog if isinstance(catalog, CatalogStore) else CatalogStore(catalog)
        self.source = source or LocalQuestionSource(self.store)
        self.repo = repo
        self.grader = grader
        self.clock = clock
        self.answers_per_minute = answers_per_minute

    @property
    def catalog(self) -> Catalog:
        """The current snapshot. Do not hold it across requests."""
        return self.store.current

    async def question(self, question_id: str) -> Question:
        """A question a session points at, loading imports another instance may have served."""
        await self.store.ensure(question_id)
        return self.catalog.get(question_id)

    async def get(self, user_id: int, session_id: UUID) -> Session:
        session = await self.repo.get_session(user_id, session_id)
        if session is None:
            raise SessionNotFound
        return session

    async def start(self, user_id: int, skill: str | None = None) -> Session:
        """Create and save a session.

        - No skill given: use the most overdue review's skill, else the catalog's first.
        - Unknown skill: raise UnknownSkill.
        - Candidates come from the question source (the catalog itself, or the MCP server
          with the catalog as fallback). Prefer one that has never been attempted. If all
          have been, reuse the one attempted longest ago.
        """
        await self.store.refresh_if_stale()
        if skill is None:
            skill = await self._default_skill(user_id)
        if skill not in self.catalog.skills():
            raise UnknownSkill
        question = await self._pick_question(user_id, skill)
        session = Session(uuid4(), skill, question.id, question.version, self.clock())
        await self.repo.save_session(user_id, session)
        return session

    async def _default_skill(self, user_id: int) -> str:
        due = await self.repo.due_reviews(user_id, self.clock())
        return due[0].skill if due else self.catalog.skills()[0]

    async def _pick_question(self, user_id: int, skill: str) -> Question:
        """Never-attempted question first, else the one attempted longest ago."""
        last_attempt: dict[str, datetime] = {}
        for attempt in await self.repo.list_attempts(user_id):
            last_attempt[attempt.question_id] = max(
                attempt.created_at, last_attempt.get(attempt.question_id, attempt.created_at)
            )
        questions = await self._candidates(skill)
        fresh = [q for q in questions if q.id not in last_attempt]
        return fresh[0] if fresh else min(questions, key=lambda q: last_attempt[q.id])

    async def _candidates(self, skill: str) -> list[Question]:
        """Source ids that exist in the snapshot and match the skill; else the catalog's own."""
        catalog = self.catalog
        ids = await self.source.candidates(catalog.topic_of(skill), skill)
        usable = [catalog.get(i) for i in dict.fromkeys(ids) if catalog.has(i)]
        return [q for q in usable if q.skill == skill] or catalog.by_skill(skill)

    def check_question(self, session: Session, question_id: str, question_version: int) -> None:
        if (session.question_id, session.question_version) != (question_id, question_version):
            raise StaleQuestion

    async def use_hint(
        self,
        user_id: int,
        session_id: UUID,
        event_id: UUID,
        question_id: str,
        question_version: int,
    ) -> HintResult:
        """Reveal the next hint (repeat the last one when they run out).

        Replaying an event_id returns the same hint and counts nothing extra.
        """
        async with self.repo.locked_session(user_id, session_id) as tx:
            session = tx.session
            question = await self.question(session.question_id)
            if event_id in session.hint_event_ids:
                return self._hint_result(question, session, event_id)
            self.check_question(session, question_id, question_version)
            if session.status is SessionStatus.COMPLETED:
                raise SessionClosed
            session = replace(session, hint_event_ids=(*session.hint_event_ids, event_id))
            await tx.save_session(session)
            return self._hint_result(question, session, event_id)

    @staticmethod
    def _hint_result(question: Question, session: Session, event_id: UUID) -> HintResult:
        total = len(question.hints)
        level = min(session.hint_event_ids.index(event_id), total - 1)
        return HintResult(session, question.hints[level], level + 1, total)

    async def submit_answer(
        self,
        user_id: int,
        session_id: UUID,
        event_id: UUID,
        question_id: str,
        question_version: int,
        answer: str,
    ) -> Attempt:
        """Grade once, then record attempt, completed session and next review together.

        - Replayed event_id for this session: return the stored attempt, don't regrade.
        - event_id used by another session: EventConflict.
        - Wrong question or version: StaleQuestion. Completed session: SessionClosed.
        - Too many recent answers from this user: RateLimited (replays are free).
        - Two identical requests arriving at the same moment must still grade once;
          the repository serialises them on the session.
        """
        async with self.repo.locked_session(user_id, session_id) as tx:
            session = tx.session
            stored = await tx.get_attempt(event_id)
            if stored is not None:
                if stored.session_id != session_id:
                    raise EventConflict
                return stored
            self.check_question(session, question_id, question_version)
            if session.status is SessionStatus.COMPLETED:
                raise SessionClosed
            await self._check_rate(tx)
            try:
                return await self._grade_and_commit(tx, event_id, answer)
            except DuplicateEventError as exc:  # same event won concurrently in another session
                raise EventConflict from exc

    async def _check_rate(self, tx: SessionTx) -> None:
        since = self.clock() - timedelta(seconds=60)
        if await tx.count_recent_attempts(since) >= self.answers_per_minute:
            raise RateLimited

    async def _grade_and_commit(self, tx: SessionTx, event_id: UUID, answer: str) -> Attempt:
        session = tx.session
        question = await self.question(session.question_id)
        verdict = await self.grader.grade(question, answer)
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
            details=verdict.details,
        )
        review = next_review(
            session.skill,
            await tx.get_review(session.skill),
            correct=verdict.correct,
            hints_used=session.hints_used,
            now=now,
        )
        completed = replace(session, status=SessionStatus.COMPLETED)
        await tx.commit_graded(attempt, completed, review)
        return attempt
