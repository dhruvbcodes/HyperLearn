"""The workflow on a real Postgres checkpointer. Set TEST_DATABASE_URL to enable."""

import asyncio
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from fakes import Clock, FakeGrader
from tutor.storage.migrate import apply_migrations
from tutor.storage.postgres import PostgresRepository
from tutor.workflow.checkpoint import PostgresCheckpointers
from tutor.workflow.events import Event
from tutor.workflow.runner import TutorWorkflow, is_paused, thread_config
from tutor.workflow.sessions import SessionService

BASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(BASE_URL is None, reason="TEST_DATABASE_URL not set")


@pytest.fixture(scope="module")
def db_url():
    schema = f"hl_graph_{uuid4().hex[:8]}"
    with psycopg.connect(BASE_URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        url = make_conninfo(BASE_URL, options=f"-c search_path={schema},public")
        apply_migrations(url)
        apply_migrations(url)  # idempotent, checkpoint setup included
        yield url
        admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


class Process:
    """What one server process holds: its own pools, service and graph."""

    def __init__(self, catalog, url, grader):
        self.repo = PostgresRepository(url)
        self.service = SessionService(catalog, self.repo, grader, Clock())
        self.workflow = TutorWorkflow(self.service, PostgresCheckpointers(url))

    async def stop(self):
        await self.workflow.close()
        await self.repo.close()


@pytest.fixture
async def process(catalog, db_url):
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("TRUNCATE users, rate_limits RESTART IDENTITY CASCADE")
    made = []

    def make(grader=None):
        made.append(Process(catalog, db_url, grader or FakeGrader()))
        return made[-1]

    yield make
    for proc in made:
        await proc.stop()


def event(session, kind, sql_text=None):
    return Event(uuid4(), kind, session.question_id, session.question_version, sql_text)


async def test_resume_on_a_new_process(process):
    first = process()
    user = await first.repo.upsert_github_user(1, "alice")
    session = await first.workflow.start(user, "ties")
    shown = await first.workflow.send_event(user, session.id, event(session, "hint"))
    assert shown.hint_level == 1
    await first.stop()

    second = process()  # new pools, new graph object, same database
    graph = await second.workflow._get_graph()
    assert is_paused(await graph.aget_state(thread_config(session.id)))
    nxt = await second.workflow.send_event(user, session.id, event(session, "hint"))
    assert nxt.hint_level == 2
    done = await second.workflow.send_event(user, session.id, event(session, "answer", "right"))
    assert done.correct and done.session.hints_used == 2


async def test_duplicate_concurrent_answer_lands_once(process):
    first, second = process(), process()
    user = await first.repo.upsert_github_user(1, "alice")
    session = await first.workflow.start(user, "ties")
    same = event(session, "answer", "right")
    results = await asyncio.gather(
        first.workflow.send_event(user, session.id, same),
        second.workflow.send_event(user, session.id, same),
        first.workflow.send_event(user, session.id, same),
    )
    assert {r.correct for r in results} == {True}
    # Duplicates inside one instance share a grading call; across instances each may grade.
    calls = first.service.grader.calls, second.service.grader.calls
    assert max(calls) == 1 and 1 <= sum(calls) <= 2
    assert len(await first.repo.list_attempts(user)) == 1
