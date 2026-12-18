import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from fakes import Clock, FakeGrader
from tutor.storage.memory import InMemoryRepository
from tutor.storage.models import SessionStatus
from tutor.workflow.checkpoint import MemoryCheckpointers
from tutor.workflow.errors import RateLimited, SessionNotFound, StaleQuestion
from tutor.workflow.events import Event
from tutor.workflow.graph import AWAIT_NODE
from tutor.workflow.runner import TutorWorkflow, is_paused, thread_config
from tutor.workflow.sessions import SessionService

USER = 1
OTHER = 2


def hint_event(session, event_id=None):
    return Event(event_id or uuid4(), "hint", session.question_id, session.question_version)


def answer_event(session, sql="right", event_id=None):
    return Event(event_id or uuid4(), "answer", session.question_id, session.question_version, sql)


class Env:
    """One 'process': a workflow over shared storage. Make another to simulate a restart."""

    def __init__(self, catalog, repo, grader, clock, saver):
        self.saver = saver
        self.service = SessionService(catalog, repo, grader, clock)
        self.workflow = TutorWorkflow(self.service, MemoryCheckpointers(saver))

    async def snapshot(self, session):
        graph = await self.workflow._get_graph()
        return await graph.aget_state(thread_config(session.id))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def env(catalog, clock):
    return Env(catalog, InMemoryRepository(), FakeGrader(), clock, InMemorySaver())


def restart(env, catalog, clock):
    """A new process: new service, workflow and graph; same database and checkpoints."""
    return Env(catalog, env.service.repo, env.service.grader, clock, env.saver)


async def test_hints_then_answer(env):
    session = await env.workflow.start(USER, "ties")
    snapshot = await env.snapshot(session)
    assert is_paused(snapshot)
    assert snapshot.tasks[0].interrupts[0].value["expect"] == ["hint", "answer"]

    first = await env.workflow.send_event(USER, session.id, hint_event(session))
    second = await env.workflow.send_event(USER, session.id, hint_event(session))
    assert (first.hint_level, first.hints_total) == (1, 2)
    assert second.hint_level == 2
    assert first.hint != second.hint
    assert second.session.hints_used == 2
    assert is_paused(await env.snapshot(session))

    done = await env.workflow.send_event(USER, session.id, answer_event(session))
    assert done.correct
    assert done.session.status is SessionStatus.COMPLETED
    snapshot = await env.snapshot(session)
    assert snapshot.next == ()
    assert snapshot.values["done"] and snapshot.values["hints_used"] == 2


async def test_wrong_answer_completes_too(env):
    session = await env.workflow.start(USER, "ties")
    outcome = await env.workflow.send_event(USER, session.id, answer_event(session, "wrong"))
    assert outcome.correct is False


async def test_same_answer_twice_grades_once(env):
    session = await env.workflow.start(USER, "ties")
    event = answer_event(session)
    first = await env.workflow.send_event(USER, session.id, event)
    second = await env.workflow.send_event(USER, session.id, event)
    assert first == second
    assert env.service.grader.calls == 1
    assert len(await env.service.repo.list_attempts(USER)) == 1


async def test_simultaneous_same_answer_grades_once(env):
    session = await env.workflow.start(USER, "ties")
    event = answer_event(session)
    results = await asyncio.gather(
        *(env.workflow.send_event(USER, session.id, event) for _ in range(3))
    )
    assert {r.correct for r in results} == {True}
    assert env.service.grader.calls == 1
    assert len(await env.service.repo.list_attempts(USER)) == 1
    assert (await env.service.repo.get_review(USER, "ties")).interval_days == 3


async def test_simultaneous_different_hints_both_served(env):
    session = await env.workflow.start(USER, "ties")
    one, two = await asyncio.gather(
        env.workflow.send_event(USER, session.id, hint_event(session)),
        env.workflow.send_event(USER, session.id, hint_event(session)),
    )
    assert {one.hint_level, two.hint_level} == {1, 2}


async def test_resume_after_restart(env, catalog, clock):
    session = await env.workflow.start(USER, "ties")
    await env.workflow.send_event(USER, session.id, hint_event(session))

    fresh = restart(env, catalog, clock)
    assert is_paused(await fresh.snapshot(session))
    second = await fresh.workflow.send_event(USER, session.id, hint_event(session))
    assert second.hint_level == 2
    done = await fresh.workflow.send_event(USER, session.id, answer_event(session))
    assert done.correct and done.session.hints_used == 2


class FlakySaver(InMemorySaver):
    """Fails the checkpoint write that follows a finished grading step, once."""

    armed = False

    async def aput_writes(self, config, writes, task_id, task_path=""):
        if self.armed and any(channel == "done" for channel, _ in writes):
            self.armed = False
            raise ConnectionError("checkpoint store went away")
        await super().aput_writes(config, writes, task_id, task_path)


async def test_crash_after_commit_then_resend(catalog, clock):
    saver = FlakySaver()
    env = Env(catalog, InMemoryRepository(), FakeGrader(), clock, saver)
    session = await env.workflow.start(USER, "ties")
    event = answer_event(session)
    saver.armed = True
    with pytest.raises(ConnectionError):
        await env.workflow.send_event(USER, session.id, event)
    # The attempt is committed, but the graph never saw the result.
    assert len(await env.service.repo.list_attempts(USER)) == 1
    assert not is_paused(await env.snapshot(session))

    fresh = restart(env, catalog, clock)
    outcome = await fresh.workflow.send_event(USER, session.id, event)
    assert outcome.correct and outcome.session.status is SessionStatus.COMPLETED
    assert env.service.grader.calls == 1
    assert len(await env.service.repo.list_attempts(USER)) == 1
    assert (await env.service.repo.get_review(USER, "ties")).interval_days == 3
    assert (await fresh.snapshot(session)).next == ()  # the stuck step was finished


async def test_session_without_a_thread_is_served_directly(env):
    session = await env.service.start(USER, "ties")  # as before the graph existed
    outcome = await env.workflow.send_event(USER, session.id, answer_event(session))
    assert outcome.correct


async def test_stale_question_does_not_advance_graph(env):
    session = await env.workflow.start(USER, "ties")
    stale = Event(uuid4(), "answer", session.question_id, session.question_version + 1, "right")
    with pytest.raises(StaleQuestion):
        await env.workflow.send_event(USER, session.id, stale)
    snapshot = await env.snapshot(session)
    assert is_paused(snapshot) and snapshot.next == (AWAIT_NODE,)
    assert (await env.workflow.send_event(USER, session.id, answer_event(session))).correct


async def test_refused_answer_keeps_thread_open(catalog, clock):
    """An error raised inside a node (here the rate limit) must not wedge the thread."""
    env = Env(catalog, InMemoryRepository(), FakeGrader(), clock, InMemorySaver())
    env.service.answers_per_minute = 0
    session = await env.workflow.start(USER, "ties")
    with pytest.raises(RateLimited):
        await env.workflow.send_event(USER, session.id, answer_event(session))
    assert is_paused(await env.snapshot(session))
    env.service.answers_per_minute = 10
    assert (await env.workflow.send_event(USER, session.id, answer_event(session))).correct


async def test_other_users_session_is_not_found(env):
    session = await env.workflow.start(USER, "ties")
    with pytest.raises(SessionNotFound):
        await env.workflow.send_event(OTHER, session.id, hint_event(session))
    with pytest.raises(SessionNotFound):
        await env.workflow.send_event(OTHER, uuid4(), hint_event(session))
    assert is_paused(await env.snapshot(session))


async def test_due_review_serves_a_fresh_question(env, clock):
    first = await env.workflow.start(USER, "ties")
    await env.workflow.send_event(USER, first.id, answer_event(first))
    clock.now += timedelta(days=30)
    second = await env.workflow.start(USER, None)
    assert second.skill == "ties"
    assert second.question_id != first.question_id
    assert is_paused(await env.snapshot(second))
