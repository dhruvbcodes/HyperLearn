"""Run against a real Postgres. Set TEST_DATABASE_URL to enable; a private schema is used."""

import asyncio
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from fakes import Clock, FakeGrader, answer, hint
from tutor.storage.migrate import MIGRATIONS_DIR, apply_migrations
from tutor.storage.models import SessionStatus
from tutor.storage.postgres import PostgresRepository
from tutor.workflow.errors import (
    EventConflict,
    RateLimited,
    SessionClosed,
    SessionNotFound,
)
from tutor.workflow.sessions import SessionService

BASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(BASE_URL is None, reason="TEST_DATABASE_URL not set")


@pytest.fixture(scope="module")
def db_url():
    """A throwaway schema per run, so no existing data is ever touched."""
    schema = f"hl_test_{uuid4().hex[:8]}"
    with psycopg.connect(BASE_URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        url = make_conninfo(BASE_URL, options=f"-c search_path={schema},public")
        apply_migrations(url)
        yield url
        admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
async def repo(db_url):
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("TRUNCATE users RESTART IDENTITY CASCADE")
    repository = PostgresRepository(db_url)
    await repository.open()
    yield repository
    await repository.close()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(catalog, repo, clock):
    return SessionService(catalog, repo, FakeGrader(), clock)


@pytest.fixture
async def alice(repo):
    return await repo.upsert_github_user(1, "alice")


@pytest.fixture
async def bob(repo):
    return await repo.upsert_github_user(2, "bob")


async def test_full_session_flow(service, alice):
    session = await service.start(alice, "ties")
    assert await service.get(alice, session.id) == session

    first_hint = uuid4()
    shown = await hint(service, alice, session, first_hint)
    replay = await hint(service, alice, session, first_hint)
    assert shown.hint == replay.hint
    assert replay.session.hints_used == 1

    attempt = await answer(service, alice, session)
    assert attempt.correct and attempt.hints_used == 1
    assert (await service.get(alice, session.id)).status is SessionStatus.COMPLETED
    assert (await service.repo.get_review(alice, "ties")).interval_days == 2
    assert await service.repo.list_attempts(alice) == [attempt]
    assert await service.repo.due_reviews(alice, service.clock()) == []
    with pytest.raises(SessionClosed):
        await answer(service, alice, session)


async def test_replayed_event_returns_stored_attempt(service, alice):
    session = await service.start(alice, "ties")
    event_id = uuid4()
    first = await answer(service, alice, session, event_id=event_id)
    assert await answer(service, alice, session, event_id=event_id) == first
    assert service.grader.calls == 1


async def test_simultaneous_duplicates_are_graded_once(service, alice):
    session = await service.start(alice, "ties")
    event_id = uuid4()
    first, second = await asyncio.gather(
        answer(service, alice, session, event_id=event_id),
        answer(service, alice, session, event_id=event_id),
    )
    assert first == second
    assert service.grader.calls == 1
    assert len(await service.repo.list_attempts(alice)) == 1


async def test_two_different_answers_cannot_both_land(service, alice):
    session = await service.start(alice, "ties")
    results = await asyncio.gather(
        answer(service, alice, session), answer(service, alice, session), return_exceptions=True
    )
    assert sum(isinstance(r, SessionClosed) for r in results) == 1
    assert len(await service.repo.list_attempts(alice)) == 1


async def test_same_event_in_two_sessions_conflicts_once(service, alice):
    first, second = await service.start(alice, "ties"), await service.start(alice, "ties")
    event_id = uuid4()
    results = await asyncio.gather(
        answer(service, alice, first, event_id=event_id),
        answer(service, alice, second, event_id=event_id),
        return_exceptions=True,
    )
    assert sum(isinstance(r, EventConflict) for r in results) == 1
    assert len(await service.repo.list_attempts(alice)) == 1


async def test_other_user_cannot_see_session(service, alice, bob):
    session = await service.start(alice, "ties")
    assert await service.repo.get_session(bob, session.id) is None
    with pytest.raises(SessionNotFound):
        await service.get(bob, session.id)
    with pytest.raises(SessionNotFound):
        await answer(service, bob, session)
    assert await service.repo.list_attempts(bob) == []


async def test_rate_limit(catalog, repo, clock, alice):
    service = SessionService(catalog, repo, FakeGrader(), clock, answers_per_minute=1)
    await answer(service, alice, await service.start(alice, "ties"))
    with pytest.raises(RateLimited):
        await answer(service, alice, await service.start(alice, "ties"))


async def test_api_token_lookup(repo, alice):
    await repo.create_api_token(alice, "cli", b"hash")
    user = await repo.user_for_token(b"hash")
    assert (user.id, user.login) == (alice, "alice")
    assert await repo.user_for_token(b"other") is None


async def test_github_user_upsert_updates_login(repo, alice):
    assert await repo.upsert_github_user(1, "alice-renamed") == alice
    assert (await repo.get_user(alice)).login == "alice-renamed"


def test_migrations_are_idempotent(db_url):
    assert apply_migrations(db_url) == []
    with psycopg.connect(db_url) as conn:
        count = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
    assert count == len(list(MIGRATIONS_DIR.glob("*.sql")))


async def test_attempt_details_survive_storage_and_replay(service, alice):
    session = await service.start(alice, "ties")
    event_id = uuid4()
    saved = await answer(service, alice, session, "details", event_id)
    assert saved.details == {"score": 1.0, "criteria": []}
    assert (await service.repo.get_attempt(event_id)).details == saved.details
    plain = await answer(service, alice, await service.start(alice, "gaps"))
    assert plain.details is None
