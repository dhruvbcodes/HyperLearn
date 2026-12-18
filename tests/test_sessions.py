import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from tutor.grading.models import Verdict
from tutor.storage.memory import InMemoryRepository
from tutor.storage.models import SessionStatus
from tutor.workflow.errors import EventConflict, SessionClosed, StaleQuestion, UnknownSkill
from tutor.workflow.sessions import SessionService


class FakeGrader:
    def __init__(self):
        self.calls = 0

    async def grade(self, question, sql):
        self.calls += 1
        await asyncio.sleep(0.01)  # a real await, so races can happen
        return Verdict(sql == "right", "feedback")


class Clock:
    now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(catalog, clock):
    return SessionService(catalog, InMemoryRepository(), FakeGrader(), clock)


def answer(service, session, sql="right", event_id=None):
    return service.submit_answer(
        session.id, event_id or uuid4(), session.question_id, session.question_version, sql
    )


def hint(service, session, event_id):
    return service.use_hint(session.id, event_id, session.question_id, session.question_version)


async def test_start_uses_requested_skill(service, catalog):
    session = await service.start("gaps")
    assert catalog.get(session.question_id).skill == "gaps"
    assert session.status is SessionStatus.AWAITING_ANSWER
    assert await service.get(session.id) == session


async def test_unknown_skill(service):
    with pytest.raises(UnknownSkill):
        await service.start("nope")


async def test_answer_records_attempt_and_review(service):
    session = await service.start("ties")
    attempt = await answer(service, session)
    assert attempt.correct
    assert (await service.get(session.id)).status is SessionStatus.COMPLETED
    assert (await service.repo.get_review("ties")).interval_days == 3


async def test_replayed_event_is_graded_once(service):
    session = await service.start("ties")
    event_id = uuid4()
    first = await answer(service, session, event_id=event_id)
    second = await answer(service, session, event_id=event_id)
    assert first == second
    assert service.grader.calls == 1
    assert len(await service.repo.list_attempts()) == 1


async def test_simultaneous_duplicates_are_graded_once(service):
    session = await service.start("ties")
    event_id = uuid4()
    first, second = await asyncio.gather(
        answer(service, session, event_id=event_id),
        answer(service, session, event_id=event_id),
    )
    assert first == second
    assert service.grader.calls == 1


async def test_two_different_answers_cannot_both_land(service):
    session = await service.start("ties")
    results = await asyncio.gather(
        answer(service, session), answer(service, session), return_exceptions=True
    )
    assert sum(isinstance(r, SessionClosed) for r in results) == 1
    assert len(await service.repo.list_attempts()) == 1


async def test_event_id_cannot_cross_sessions(service):
    first, second = await service.start("ties"), await service.start("ties")
    event_id = uuid4()
    await answer(service, first, event_id=event_id)
    with pytest.raises(EventConflict):
        await answer(service, second, event_id=event_id)


async def test_stale_version_rejected(service):
    session = await service.start("ties")
    with pytest.raises(StaleQuestion):
        await service.submit_answer(session.id, uuid4(), session.question_id, 99, "right")


async def test_hint_counts_once_per_event_and_shortens_interval(service, catalog):
    session = await service.start("ties")
    event_id = uuid4()
    first = await hint(service, session, event_id)
    replay = await hint(service, session, event_id)
    assert first.hint == replay.hint == catalog.get(session.question_id).hints[0]
    assert replay.session.hints_used == 1
    attempt = await answer(service, session)
    assert attempt.hints_used == 1
    assert (await service.repo.get_review("ties")).interval_days == 2


async def test_due_review_brings_a_fresh_question(service, clock):
    first = await service.start("gaps")
    await answer(service, first, sql="wrong")
    clock.now += timedelta(days=2)
    second = await service.start()
    assert second.skill == "gaps"
    assert second.question_id != first.question_id
