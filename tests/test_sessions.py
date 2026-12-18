import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest

from fakes import Clock, FakeGrader, answer, hint
from tutor.storage.memory import InMemoryRepository
from tutor.storage.models import SessionStatus
from tutor.workflow.errors import (
    EventConflict,
    RateLimited,
    SessionClosed,
    SessionNotFound,
    StaleQuestion,
    UnknownSkill,
)
from tutor.workflow.sessions import SessionService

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
