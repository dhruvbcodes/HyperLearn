"""Session rules. Code owns transitions, attempt counts and progress."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Protocol
from uuid import UUID, uuid4

from tutor.decks.models import DeckQuestion, is_deck_question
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
    TooManyOpenSessions,
    UnknownSkill,
)

# Counted over a day, so abandoned sessions never lock a learner out for good.
MAX_OPEN_SESSIONS = 20
OPEN_SESSION_WINDOW = timedelta(days=1)
ANSWER_BUCKET = "answer"
RATE_WINDOW_S = 60


class Grader(Protocol):
    async def grade(self, question: Question, answer: str, user_id: int) -> Verdict: ...


class Decks(Protocol):
    """One user's generated questions. Someone else's ids behave like unknown ones."""

    async def skills(self, user_id: int) -> list[str]: ...
    async def questions(self, user_id: int, deck_id: str) -> list[DeckQuestion]: ...
    async def find(self, user_id: int, question_id: str) -> DeckQuestion | None: ...


@dataclass(frozen=True)
class Served:
    """A question as one user's session sees it."""

    question: Question
    source_note: str | None = None
    source_changed: bool = False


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
        decks: Decks | None = None,
    ) -> None:
        self.store = catalog if isinstance(catalog, CatalogStore) else CatalogStore(catalog)
        self.source = source or LocalQuestionSource(self.store)
        self.decks = decks
        self.repo = repo
        self.grader = grader
        self.clock = clock
        self.answers_per_minute = answers_per_minute
        # Same-instance duplicates of an event being graded share one grading call.
        self._grading: dict[tuple[UUID, UUID], asyncio.Task[Verdict]] = {}

    @property
    def catalog(self) -> Catalog:
        """The current snapshot. Do not hold it across requests."""
        return self.store.current

    async def find(self, user_id: int, question_id: str) -> Served:
        """The question a session points at: from the catalog, else from this user's decks.

        A question that is gone (a deleted deck) reads like a missing session.
        """
        if not self.catalog.has(question_id):
            if is_deck_question(question_id):
                item = await self.decks.find(user_id, question_id) if self.decks else None
                if item is None:
                    raise SessionNotFound
                return Served(item.question, item.source_path, item.stale)
            await self.store.ensure(question_id)  # an import another instance may have served
            if not self.catalog.has(question_id):
                raise SessionNotFound
        return Served(self.catalog.get(question_id))

    async def question(self, user_id: int, question_id: str) -> Question:
        return (await self.find(user_id, question_id)).question

    async def get(self, user_id: int, session_id: UUID) -> Session:
        session = await self.repo.get_session(user_id, session_id)
        if session is None:
            raise SessionNotFound
        return session

    async def start(self, user_id: int, skill: str | None = None) -> Session:
        """Create and save a session.

        - No skill given (Suggested): the most overdue review's skill; else the first
          catalog or deck skill never attempted; else the skill whose review is due soonest.
          Reviews for skills that no longer exist are ignored.
        - Unknown skill, or a deck that is not this user's: raise UnknownSkill.
        - Candidates come from the question source (the catalog itself, or the MCP server
          with the catalog as fallback), or from the deck itself. Prefer one that has never
          been attempted. If all have been, reuse the one attempted longest ago.
        """
        since = self.clock() - OPEN_SESSION_WINDOW
        if await self.repo.count_open_sessions(user_id, since) >= MAX_OPEN_SESSIONS:
            raise TooManyOpenSessions
        await self.store.refresh_if_stale()
        if skill is None:
            skill = await self._default_skill(user_id)
        if skill in self.catalog.skills():
            question = await self._pick_question(user_id, await self._candidates(skill))
        else:
            question = await self._pick_deck_question(user_id, skill)
        session = Session(uuid4(), skill, question.id, question.version, self.clock())
        await self.repo.save_session(user_id, session)
        return session

    async def _default_skill(self, user_id: int) -> str:
        """Overdue first, then untouched, then soonest: nothing due must not mean one skill."""
        skills = self.catalog.skills()
        if self.decks is not None:
            skills += await self.decks.skills(user_id)
        reviews = [r for r in await self.repo.list_reviews(user_id) if r.skill in skills]
        soonest = min(reviews, key=lambda r: r.due_at, default=None)
        if soonest is not None and soonest.due_at <= self.clock():
            return soonest.skill
        attempted = {a.skill for a in await self.repo.list_attempts(user_id)}
        untouched = next((s for s in skills if s not in attempted), None)
        if untouched is not None:
            return untouched
        return soonest.skill if soonest else skills[0]

    async def _pick_deck_question(self, user_id: int, skill: str) -> Question:
        """Questions whose note has changed are only asked when no others are left."""
        items = await self.decks.questions(user_id, skill) if self.decks else []
        if not items:
            raise UnknownSkill
        current = [i for i in items if not i.stale] or items
        return await self._pick_question(user_id, [i.question for i in current])

    async def _pick_question(self, user_id: int, questions: list[Question]) -> Question:
        """Never-attempted question first, else the one attempted longest ago."""
        last_attempt: dict[str, datetime] = {}
        for attempt in await self.repo.list_attempts(user_id):
            last_attempt[attempt.question_id] = max(
                attempt.created_at, last_attempt.get(attempt.question_id, attempt.created_at)
            )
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
        # The question is resolved first: loading it may need a connection of its own.
        session = await self.get(user_id, session_id)
        question = await self.question(user_id, session.question_id)
        async with self.repo.locked_session(user_id, session_id) as tx:
            session = tx.session
            if event_id in session.hint_event_ids:
                return self._hint_result(question, session, event_id)
            self.check_question(session, question_id, question_version)
            self._require_open(session)
            session = replace(session, hint_event_ids=(*session.hint_event_ids, event_id))
            await tx.save_session(session)
            return self._hint_result(question, session, event_id)

    @staticmethod
    def _hint_result(question: Question, session: Session, event_id: UUID) -> HintResult:
        total = len(question.hints)
        level = min(session.hint_event_ids.index(event_id), total - 1)
        return HintResult(session, question.hints[level], level + 1, total)

    @staticmethod
    def _require_open(session: Session) -> None:
        if session.status is SessionStatus.COMPLETED:
            raise SessionClosed

    async def submit_answer(
        self,
        user_id: int,
        session_id: UUID,
        event_id: UUID,
        question_id: str,
        question_version: int,
        answer: str,
    ) -> Attempt:
        """Grade, then record attempt, completed session and next review together.

        - Replayed event_id for this session: return the stored attempt, don't regrade.
        - event_id used by another session: EventConflict.
        - Wrong question or version: StaleQuestion. Completed session: SessionClosed.
        - Too many recent answers from this user: RateLimited (replays are free).

        No connection is held while grading, which can take many seconds. Instead:
        1. a short transaction admits the answer (checks, rate limit);
        2. grading runs with nothing locked;
        3. a second short transaction re-checks and records. The attempts primary key
           still allows exactly one attempt per event, so two requests grading the same
           event at once (on different instances) both end up with the stored attempt.
        """
        session = await self.get(user_id, session_id)
        question = await self.question(user_id, session.question_id)
        replayed = await self._admit(user_id, session_id, event_id, question_id, question_version)
        if replayed is not None:
            return replayed
        verdict = await self._grade_once(user_id, session_id, event_id, question, answer)
        return await self._record(user_id, session_id, event_id, question, verdict)

    async def _admit(
        self,
        user_id: int,
        session_id: UUID,
        event_id: UUID,
        question_id: str,
        question_version: int,
    ) -> Attempt | None:
        """The stored attempt for a replayed event, or None once this answer may be graded."""
        async with self.repo.locked_session(user_id, session_id) as tx:
            stored = await self._stored_attempt(tx, session_id, event_id)
            if stored is not None:
                return stored
            self.check_question(tx.session, question_id, question_version)
            self._require_open(tx.session)
            if not await tx.hit(
                ANSWER_BUCKET, self.answers_per_minute, RATE_WINDOW_S, self.clock()
            ):
                raise RateLimited
        return None

    @staticmethod
    async def _stored_attempt(tx: SessionTx, session_id: UUID, event_id: UUID) -> Attempt | None:
        stored = await tx.get_attempt(event_id)
        if stored is not None and stored.session_id != session_id:
            raise EventConflict
        return stored

    async def _grade_once(
        self, user_id: int, session_id: UUID, event_id: UUID, question: Question, answer: str
    ) -> Verdict:
        key = (session_id, event_id)
        task = self._grading.get(key)
        if task is None:
            task = self._grading[key] = asyncio.create_task(
                self.grader.grade(question, answer, user_id)
            )
            task.add_done_callback(partial(self._grading_done, key))
        # Shielded: one caller giving up must not cancel grading another caller waits on.
        return await asyncio.shield(task)

    def _grading_done(self, key: tuple[UUID, UUID], task: asyncio.Task[Verdict]) -> None:
        self._grading.pop(key, None)
        if not task.cancelled():
            task.exception()  # mark retrieved; callers see it through their own await

    async def _record(
        self, user_id: int, session_id: UUID, event_id: UUID, question: Question, verdict: Verdict
    ) -> Attempt:
        async with self.repo.locked_session(user_id, session_id) as tx:
            stored = await self._stored_attempt(tx, session_id, event_id)
            if stored is not None:
                return stored  # a duplicate finished first
            session = tx.session
            self._require_open(session)  # a different answer completed the session meanwhile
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
            try:
                await tx.commit_graded(
                    attempt, replace(session, status=SessionStatus.COMPLETED), review
                )
            except DuplicateEventError as exc:  # same event won concurrently in another session
                raise EventConflict from exc
            return attempt
