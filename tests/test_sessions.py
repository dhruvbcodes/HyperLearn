import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest

from fakes import Clock, FakeGrader, answer, hint
from tutor.progress.scheduler import next_review
from tutor.storage.memory import InMemoryRepository
from tutor.storage.models import SessionStatus
from tutor.workflow.errors import (
    EventConflict,
    GradingUnavailable,
    RateLimited,
    SessionClosed,
    SessionNotFound,
    StaleQuestion,
    TooManyOpenSessions,
    UnknownSkill,
)
from tutor.workflow.sessions import MAX_OPEN_SESSIONS, SessionService

USER = 1
OTHER = 2


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(catalog, clock):
    return SessionService(catalog, InMemoryRepository(), FakeGrader(), clock)


async def test_start_uses_requested_skill(service, catalog):
    session = await service.start(USER, "gaps")
    assert catalog.get(session.question_id).skill == "gaps"
    assert session.status is SessionStatus.AWAITING_ANSWER
    assert await service.get(USER, session.id) == session


async def test_unknown_skill(service):
    with pytest.raises(UnknownSkill):
        await service.start(USER, "nope")


async def test_answer_records_attempt_and_review(service):
    session = await service.start(USER, "ties")
    attempt = await answer(service, USER, session)
    assert attempt.correct
    assert (await service.get(USER, session.id)).status is SessionStatus.COMPLETED
    assert (await service.repo.get_review(USER, "ties")).interval_days == 3


async def test_replayed_event_is_graded_once(service):
    session = await service.start(USER, "ties")
    event_id = uuid4()
    first = await answer(service, USER, session, event_id=event_id)
    second = await answer(service, USER, session, event_id=event_id)
    assert first == second
    assert service.grader.calls == 1
    assert len(await service.repo.list_attempts(USER)) == 1


async def test_simultaneous_duplicates_are_graded_once(service):
    session = await service.start(USER, "ties")
    event_id = uuid4()
    first, second = await asyncio.gather(
        answer(service, USER, session, event_id=event_id),
        answer(service, USER, session, event_id=event_id),
    )
    assert first == second
    assert service.grader.calls == 1


async def test_duplicates_on_two_instances_record_one_attempt(catalog, clock):
    repo = InMemoryRepository()
    first = SessionService(catalog, repo, FakeGrader(), clock)
    second = SessionService(catalog, repo, FakeGrader(), clock)  # another serverless instance
    session = await first.start(USER, "ties")
    event_id = uuid4()
    results = await asyncio.gather(
        answer(first, USER, session, event_id=event_id),
        answer(second, USER, session, event_id=event_id),
    )
    assert results[0] == results[1]
    assert len(await repo.list_attempts(USER)) == 1
    assert first.grader.calls + second.grader.calls <= 2  # each may grade; one attempt lands


class BlockedGrader:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def grade(self, question, answer, user_id):
        self.started.set()
        await self.release.wait()
        return await FakeGrader().grade(question, answer, user_id)


async def test_session_is_not_locked_while_grading(catalog, clock):
    repo = InMemoryRepository()
    grader = BlockedGrader()
    service = SessionService(catalog, repo, grader, clock)
    session = await service.start(USER, "ties")
    pending = asyncio.create_task(answer(service, USER, session))
    await grader.started.wait()
    async with asyncio.timeout(1):  # would hang if grading still held the session lock
        async with repo.locked_session(USER, session.id):
            pass
    grader.release.set()
    assert (await pending).correct


async def test_rate_limit_counts_answers_started_even_when_grading_fails(catalog, clock):
    class Failing:
        async def grade(self, question, answer, user_id):
            raise GradingUnavailable

    service = SessionService(catalog, InMemoryRepository(), Failing(), clock, answers_per_minute=2)
    session = await service.start(USER, "ties")
    for _ in range(2):
        with pytest.raises(GradingUnavailable):
            await answer(service, USER, session)
    with pytest.raises(RateLimited):
        await answer(service, USER, session)


async def test_open_sessions_are_capped(service):
    for _ in range(MAX_OPEN_SESSIONS):
        await service.start(USER, "ties")
    with pytest.raises(TooManyOpenSessions):
        await service.start(USER, "ties")
    assert (await service.start(OTHER, "ties")).skill == "ties"


async def test_abandoned_sessions_stop_counting_after_a_day(service, clock):
    for _ in range(MAX_OPEN_SESSIONS):
        await service.start(USER, "ties")
    clock.now += timedelta(days=1)
    assert (await service.start(USER, "ties")).skill == "ties"


async def test_finishing_a_session_frees_an_open_slot(service):
    sessions = [await service.start(USER, "ties") for _ in range(MAX_OPEN_SESSIONS)]
    await answer(service, USER, sessions[0])
    assert (await service.start(USER, "ties")).skill == "ties"


async def test_two_different_answers_cannot_both_land(service):
    session = await service.start(USER, "ties")
    results = await asyncio.gather(
        answer(service, USER, session),
        answer(service, USER, session),
        return_exceptions=True,
    )
    assert sum(isinstance(r, SessionClosed) for r in results) == 1
    assert len(await service.repo.list_attempts(USER)) == 1


async def test_event_id_cannot_cross_sessions(service):
    first, second = await service.start(USER, "ties"), await service.start(USER, "ties")
    event_id = uuid4()
    await answer(service, USER, first, event_id=event_id)
    with pytest.raises(EventConflict):
        await answer(service, USER, second, event_id=event_id)


async def test_event_id_cannot_cross_users(service):
    mine, theirs = await service.start(USER, "ties"), await service.start(OTHER, "ties")
    event_id = uuid4()
    await answer(service, USER, mine, event_id=event_id)
    with pytest.raises(EventConflict):
        await answer(service, OTHER, theirs, event_id=event_id)


async def test_stale_version_rejected(service):
    session = await service.start(USER, "ties")
    with pytest.raises(StaleQuestion):
        await service.submit_answer(USER, session.id, uuid4(), session.question_id, 99, "right")


async def test_hint_counts_once_per_event_and_shortens_interval(service, catalog):
    session = await service.start(USER, "ties")
    event_id = uuid4()
    first = await hint(service, USER, session, event_id)
    replay = await hint(service, USER, session, event_id)
    assert first.hint == replay.hint == catalog.get(session.question_id).hints[0]
    assert replay.session.hints_used == 1
    attempt = await answer(service, USER, session)
    assert attempt.hints_used == 1
    assert (await service.repo.get_review(USER, "ties")).interval_days == 2


async def test_due_review_brings_a_fresh_question(service, clock):
    first = await service.start(USER, "gaps")
    await answer(service, USER, first, sql="wrong")
    clock.now += timedelta(days=2)
    second = await service.start(USER)
    assert second.skill == "gaps"
    assert second.question_id != first.question_id


async def test_other_user_cannot_see_or_touch_session(service):
    session = await service.start(USER, "ties")
    with pytest.raises(SessionNotFound):
        await service.get(OTHER, session.id)
    with pytest.raises(SessionNotFound):
        await answer(service, OTHER, session)
    with pytest.raises(SessionNotFound):
        await hint(service, OTHER, session, uuid4())


async def test_progress_is_per_user(service):
    await answer(service, USER, await service.start(USER, "ties"))
    assert await service.repo.get_review(OTHER, "ties") is None
    assert await service.repo.list_attempts(OTHER) == []


async def test_rate_limit_blocks_new_answers_but_not_replays(catalog, clock):
    service = SessionService(
        catalog, InMemoryRepository(), FakeGrader(), clock, answers_per_minute=2
    )
    sessions = [await service.start(USER, "ties") for _ in range(3)]
    first = await answer(service, USER, sessions[0])
    await answer(service, USER, sessions[1])
    with pytest.raises(RateLimited):
        await answer(service, USER, sessions[2])
    replay = await answer(service, USER, sessions[0], event_id=first.event_id)
    assert replay == first
    assert (await answer(service, OTHER, await service.start(OTHER, "ties"))).correct
    clock.now += timedelta(seconds=61)
    assert (await answer(service, USER, sessions[2])).correct


async def test_cancelled_caller_does_not_cancel_a_shared_grading(catalog, clock):
    grader = BlockedGrader()
    service = SessionService(catalog, InMemoryRepository(), grader, clock)
    session = await service.start(USER, "ties")
    event_id = uuid4()
    first = asyncio.create_task(answer(service, USER, session, event_id=event_id))
    await grader.started.wait()
    second = asyncio.create_task(answer(service, USER, session, event_id=event_id))
    await asyncio.sleep(0)
    first.cancel()
    grader.release.set()
    assert (await second).correct
    assert len(await service.repo.list_attempts(USER)) == 1


async def test_session_keeps_its_pinned_version_after_the_catalog_bumps(catalog, clock):
    from test_catalog_store import FlakySource, Time, sql_question
    from tutor.api.routes import to_response
    from tutor.questions.store import TTL_S, CatalogStore

    ticks = Time()
    first = sql_question("imp:b", "brand-new", "new-topic")
    source = FlakySource([first], [first.model_copy(update={"version": 2, "prompt": "newer"})])
    store = CatalogStore(catalog, source, clock=ticks)
    service = SessionService(store, InMemoryRepository(), FakeGrader(), clock)
    session = await service.start(USER, "brand-new")
    assert session.question_version == 1

    ticks.now += TTL_S + 1
    await store.refresh_if_stale()
    assert store.current.get("imp:b").version == 2

    shown = (await to_response(service, USER, session)).question
    assert (shown.version, shown.prompt) == (1, "newer")  # newest content, the session's version
    attempt = await service.submit_answer(
        USER, session.id, uuid4(), shown.id, shown.version, "right"
    )
    assert attempt.correct and attempt.question_version == 2  # graded against what was served


# --- the suggested skill ---


async def finish(service, skill=None, sql="right"):
    """Start a session (Suggested unless a skill is given) and answer it."""
    session = await service.start(USER, skill)
    await answer(service, USER, session, sql)
    return session.skill


async def test_suggested_prefers_the_most_overdue_review(service, catalog, clock):
    first, second = catalog.skills()[1:3]
    start = clock()
    await finish(service, first)  # due in 3 days
    await finish(service, second, "wrong")  # due in 1 day, so overdue for longer
    clock.now = start + timedelta(days=5)
    assert (await service.start(USER)).skill == second


async def test_suggested_picks_a_never_attempted_skill_when_nothing_is_due(service, catalog):
    skills = catalog.skills()
    await finish(service, skills[0])
    await finish(service, skills[2])
    assert (await service.start(USER)).skill == skills[1]


async def test_suggested_picks_the_soonest_review_when_all_were_attempted(service, catalog, clock):
    soonest = catalog.skills()[-1]
    for skill in catalog.skills():
        await finish(service, skill, "wrong" if skill == soonest else "right")
    assert (await service.start(USER)).skill == soonest  # not due yet, but first in line


async def test_suggested_ignores_reviews_for_skills_gone_from_the_catalog(service, catalog, clock):
    old = next_review("retired-skill", None, correct=False, hints_used=0, now=clock())
    service.repo._reviews[(USER, old.skill)] = old
    clock.now += timedelta(days=30)
    assert (await service.start(USER)).skill == catalog.skills()[0]
    for skill in catalog.skills():
        await finish(service, skill)
    assert (await service.start(USER)).skill in catalog.skills()


@pytest.mark.parametrize("step", [timedelta(0), timedelta(days=1)])
async def test_repeated_suggested_sessions_visit_every_skill(service, catalog, clock, step):
    service.answers_per_minute = 10_000
    visited = set()
    for _ in range(len(catalog.skills()) * 3):
        visited.add(await finish(service))
        clock.now += step
    assert visited == set(catalog.skills())
