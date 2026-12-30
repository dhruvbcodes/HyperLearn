"""Run against a real Postgres. Set TEST_DATABASE_URL to enable; a private schema is used."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from fakes import Clock, FakeGrader, answer, hint
from tutor.progress.summary import summarize
from tutor.questions.store import CatalogStore
from tutor.storage import rate_limits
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
        conn.execute("TRUNCATE users, rate_limits RESTART IDENTITY CASCADE")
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


# --- no connection is held across slow work ---


@pytest.fixture
async def tiny_repo(db_url):
    """One pooled connection: anything that needs a second one while holding the first hangs."""
    repository = PostgresRepository(db_url, max_size=1)
    await repository.open()
    yield repository
    await repository.close()


class NeedsAConnection(FakeGrader):
    def __init__(self, repo):
        super().__init__()
        self.repo = repo

    async def grade(self, question, sql, user_id):
        await self.repo.get_user(1)  # takes a pooled connection, like a real grader's queue wait
        return await super().grade(question, sql, user_id)


async def test_grading_holds_no_connection(catalog, tiny_repo, clock, alice):
    service = SessionService(catalog, tiny_repo, NeedsAConnection(tiny_repo), clock)
    session = await service.start(alice, "ties")
    async with asyncio.timeout(5):
        assert (await answer(service, alice, session)).correct


class LoadsThroughTheRepo:
    def __init__(self, repo, question):
        self.repo, self.question = repo, question

    async def load_imported(self):
        async with self.repo.connection() as conn:
            await conn.execute("SELECT 1")
        return [self.question]


async def test_hint_loads_the_question_before_locking(catalog, tiny_repo, clock, alice):
    from test_catalog_store import sql_question

    imported = sql_question("imp:b", "brand-new", "new-topic")
    source = LoadsThroughTheRepo(tiny_repo, imported)
    session = await SessionService(
        CatalogStore(catalog, source), tiny_repo, FakeGrader(), clock
    ).start(alice, "brand-new")
    cold = SessionService(CatalogStore(catalog, source), tiny_repo, FakeGrader(), clock)
    async with asyncio.timeout(5):  # a cold instance must load the import to show the hint
        assert (await hint(cold, alice, session, uuid4())).level == 1
        assert (await answer(cold, alice, session)).correct


async def test_duplicates_on_two_instances_record_one_attempt(catalog, db_url, clock, alice):
    other = PostgresRepository(db_url)
    await other.open()
    try:
        first = SessionService(catalog, PostgresRepository(db_url), FakeGrader(), clock)
        second = SessionService(catalog, other, FakeGrader(), clock)
        session = await first.start(alice, "ties")
        event_id = uuid4()
        a, b = await asyncio.gather(
            answer(first, alice, session, event_id=event_id),
            answer(second, alice, session, event_id=event_id),
        )
        assert a == b
        assert len(await other.list_attempts(alice)) == 1
    finally:
        await other.close()
        await first.repo.close()


# --- shared rate limits ---

NOW = datetime(2026, 1, 1, 12, 0, 30, tzinfo=UTC)


async def test_hits_are_counted_atomically_across_connections(repo, alice):
    results = await asyncio.gather(*(repo.hit(alice, "b", 5, 60, NOW) for _ in range(20)))
    assert results.count(True) == 5


async def test_hit_windows_users_and_buckets_are_separate(repo, alice, bob):
    assert await repo.hit(alice, "b", 1, 60, NOW)
    assert not await repo.hit(alice, "b", 1, 60, NOW)
    assert await repo.hit(bob, "b", 1, 60, NOW)
    assert await repo.hit(alice, "other", 1, 60, NOW)
    assert await repo.hit(alice, "b", 1, 60, NOW + timedelta(seconds=60))


async def test_global_bucket_needs_no_user(repo):
    assert await repo.hit(rate_limits.GLOBAL_USER_ID, "llm-global", 1, 86_400, NOW)
    assert not await repo.hit(rate_limits.GLOBAL_USER_ID, "llm-global", 1, 86_400, NOW)


async def test_old_windows_are_pruned(repo, alice, db_url, monkeypatch):
    await repo.hit(alice, "b", 5, 60, NOW)
    monkeypatch.setattr("tutor.storage.postgres.should_prune", lambda: True)
    await repo.hit(alice, "b", 5, 60, NOW + timedelta(days=3))
    with psycopg.connect(db_url) as conn:
        starts = [r[0] for r in conn.execute("SELECT window_start FROM rate_limits")]
    assert len(starts) == 1 and starts[0] > NOW + timedelta(days=2)


async def test_rate_limit_is_shared_between_instances(catalog, db_url, clock, alice):
    other = PostgresRepository(db_url)
    await other.open()
    try:
        first = SessionService(catalog, PostgresRepository(db_url), FakeGrader(), clock, 1)
        second = SessionService(catalog, other, FakeGrader(), clock, 1)
        await answer(first, alice, await first.start(alice, "ties"))
        with pytest.raises(RateLimited):
            await answer(second, alice, await second.start(alice, "gaps"))
    finally:
        await other.close()
        await first.repo.close()


# --- tokens and browser sessions ---


async def test_expired_token_finds_no_user_and_is_not_marked_used(repo, alice, db_url):
    await repo.create_api_token(alice, "old", b"old", expires_at=NOW - timedelta(days=200))
    await repo.create_api_token(alice, "fresh", b"fresh")
    assert await repo.user_for_token(b"old") is None
    assert (await repo.user_for_token(b"fresh")).id == alice
    old, fresh = await repo.list_api_tokens(alice)
    assert old.last_used_at is None and fresh.last_used_at is not None
    assert timedelta(days=89) < fresh.expires_at - datetime.now(UTC) <= timedelta(days=90)


async def test_tokens_are_listed_and_deleted_per_user(repo, alice, bob):
    await repo.create_api_token(alice, "mine", b"a")
    await repo.create_api_token(bob, "theirs", b"b")
    (mine,) = await repo.list_api_tokens(alice)
    assert not await repo.delete_api_token(bob, mine.id)
    assert await repo.user_for_token(b"a") is not None
    assert await repo.delete_api_token(alice, mine.id)
    assert await repo.user_for_token(b"a") is None
    assert not await repo.delete_api_token(alice, mine.id)


async def test_session_version_starts_at_one_and_bumps(repo, alice):
    assert (await repo.get_user(alice)).session_version == 1
    await repo.bump_session_version(alice)
    assert (await repo.get_user(alice)).session_version == 2
    await repo.upsert_github_user(1, "alice-renamed")
    assert (await repo.get_user(alice)).session_version == 2


async def test_open_sessions_are_counted_per_user(service, repo, alice, bob):
    first = await service.start(alice, "ties")
    await service.start(alice, "gaps")
    await service.start(bob, "ties")
    before = first.created_at - timedelta(seconds=1)
    assert await repo.count_open_sessions(alice, before) == 2
    await answer(service, alice, first)
    assert await repo.count_open_sessions(alice, before) == 1
    later = first.created_at + timedelta(days=1)
    assert await repo.count_open_sessions(alice, later) == 0


# --- progress ---


async def test_reviews_are_listed_per_user(service, repo, alice, bob, clock):
    await answer(service, alice, await service.start(alice, "ties"))
    await answer(service, alice, await service.start(alice, "gaps"), "wrong")
    await answer(service, bob, await service.start(bob, "partitions"))
    assert [r.skill for r in await repo.list_reviews(alice)] == ["gaps", "ties"]  # soonest first
    assert [r.skill for r in await repo.list_reviews(bob)] == ["partitions"]

    attempts = await repo.list_attempts(alice)
    reviews = await repo.list_reviews(alice)
    rows = summarize(service.catalog.skills_by_topic(), attempts, reviews, clock())
    by_skill = {row.skill: row for row in rows}
    assert (by_skill["ties"].attempts, by_skill["ties"].independent) == (1, 1)
    assert (by_skill["gaps"].attempts, by_skill["gaps"].independent) == (1, 0)
    assert by_skill["partitions"].attempts == 0
