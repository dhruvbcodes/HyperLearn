"""The import pipeline against a real Postgres. Set TEST_DATABASE_URL; a private schema is used."""

import asyncio
import json
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from fakes import Clock
from tutor.config import PROJECT_ROOT, Settings
from tutor.grading.runner import SandboxRunner
from tutor.grading.service import SqlGrader
from tutor.questions import importer
from tutor.questions.catalog import Catalog
from tutor.questions.importer import ImportFailed, run_import
from tutor.questions.sources.playwright_demo import PROVIDER
from tutor.questions.sources.scraped import ImportedQuestion
from tutor.questions.store import CatalogStore
from tutor.storage.catalog_pg import PostgresImportedQuestions
from tutor.storage.migrate import apply_migrations
from tutor.storage.postgres import PostgresRepository
from tutor.workflow.sessions import SessionService

BASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(BASE_URL is None, reason="TEST_DATABASE_URL not set")

SOURCE_URL = "http://demo.test/demo/questions"
DEMO = json.loads((PROJECT_ROOT / "fixtures" / "demo_source.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def db_url():
    schema = f"hl_test_{uuid4().hex[:8]}"
    with psycopg.connect(BASE_URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        url = make_conninfo(BASE_URL, options=f"-c search_path={schema},public")
        apply_migrations(url)
        yield url
        admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture(autouse=True)
def clean(db_url):
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("TRUNCATE catalog_questions")


@pytest.fixture
def settings(db_url):
    return Settings(_env_file=None, database_url=db_url)


def imported(**changes) -> list[ImportedQuestion]:
    items = []
    for raw in DEMO["questions"]:
        fields = {k: v for k, v in raw.items() if k != "version"}
        items.append(
            ImportedQuestion(**{**fields, "source_url": SOURCE_URL, "license": DEMO["license"]})
        )
    return [item.model_copy(update=changes.get(item.provider_id, {})) for item in items]


def scraper_of(items):
    async def scrape(url):
        assert url == SOURCE_URL
        return items

    return scrape


def rows(db_url, columns="provider_id, version"):
    with psycopg.connect(db_url) as conn:
        query = f"SELECT {columns} FROM catalog_questions ORDER BY provider_id"  # noqa: S608
        return conn.execute(query).fetchall()


async def test_first_run_inserts_with_provenance(settings, db_url):
    counts = await run_import(scraper_of(imported()), SOURCE_URL, settings)
    assert (counts.inserted, counts.updated, counts.unchanged, counts.rejected) == (4, 0, 0, 0)
    stored = rows(db_url, "id, version, source_url, license, grader_type")
    assert len(stored) == 4
    assert all(row[1:] == (1, SOURCE_URL, DEMO["license"], "sql") for row in stored)
    assert stored[0][0].startswith(f"{PROVIDER}:")


async def test_rerun_changes_nothing(settings, db_url):
    await run_import(scraper_of(imported()), SOURCE_URL, settings)
    before = rows(db_url, "id, version, content_hash, updated_at")
    counts = await run_import(scraper_of(imported()), SOURCE_URL, settings)
    assert (counts.inserted, counts.updated, counts.unchanged) == (0, 0, 4)
    assert rows(db_url, "id, version, content_hash, updated_at") == before


async def test_changed_question_gets_a_new_version(settings, db_url):
    await run_import(scraper_of(imported()), SOURCE_URL, settings)
    edit = {"demo-next-login": {"prompt": "A reworded prompt."}}
    counts = await run_import(scraper_of(imported(**edit)), SOURCE_URL, settings)
    assert (counts.inserted, counts.updated, counts.unchanged) == (0, 1, 3)
    versions = dict(rows(db_url))
    assert versions["demo-next-login"] == 2
    assert [v for k, v in versions.items() if k != "demo-next-login"] == [1, 1, 1]
    assert ("A reworded prompt.",) in rows(db_url, "prompt")


async def test_dropped_questions_are_kept(settings, db_url):
    await run_import(scraper_of(imported()), SOURCE_URL, settings)
    await run_import(scraper_of(imported()[:1]), SOURCE_URL, settings)
    assert len(rows(db_url)) == 4


async def test_dry_run_writes_nothing(settings, db_url):
    counts = await run_import(scraper_of(imported()), SOURCE_URL, settings, dry_run=True)
    assert counts.inserted == 4
    assert rows(db_url) == []


async def test_reference_sql_that_fails_is_rejected(settings, db_url):
    broken = {
        "demo-next-login": {"reference_sql": "SELECT nope FROM logins"},
        "demo-percent-rank": {"reference_sql": "DELETE FROM employees"},
    }
    counts = await run_import(scraper_of(imported(**broken)), SOURCE_URL, settings)
    assert (counts.inserted, counts.rejected) == (2, 2)
    stored = {row[0] for row in rows(db_url)}
    assert stored == {"demo-payroll-share", "demo-moving-average"}


@pytest.mark.parametrize(
    "change",
    [
        {"topic": "Not A Slug"},
        {"difficulty": "impossible"},
        {"datasets": ("visible", "missing")},
        {"datasets": ()},
        {"hints": ()},
        {"source_url": "file:///etc/passwd"},
        {"license": ""},
        {"provider_id": "../x"},
        {"prompt": "x" * 5_000},
    ],
)
async def test_invalid_items_are_rejected(settings, db_url, change):
    items = imported(**{"demo-next-login": change})
    counts = await run_import(scraper_of(items), SOURCE_URL, settings)
    assert (counts.inserted, counts.rejected) == (3, 1)
    assert "demo-next-login" not in {row[0] for row in rows(db_url)}


async def test_duplicate_provider_ids_are_deduped(settings, db_url):
    items = imported()
    counts = await run_import(scraper_of([*items, items[0]]), SOURCE_URL, settings)
    assert (counts.inserted, counts.rejected) == (4, 1)


async def test_nothing_valid_fails_and_leaves_the_catalog_alone(settings, db_url):
    await run_import(scraper_of(imported()), SOURCE_URL, settings)
    before = rows(db_url, "id, version, content_hash")
    junk = [item.model_copy(update={"reference_sql": "SELECT"}) for item in imported()]
    with pytest.raises(ImportFailed):
        await run_import(scraper_of(junk), SOURCE_URL, settings)
    with pytest.raises(ImportFailed):
        await run_import(scraper_of([]), SOURCE_URL, settings)
    assert rows(db_url, "id, version, content_hash") == before


def test_scraper_failure_exits_nonzero_and_leaves_the_catalog_alone(
    monkeypatch, settings, db_url, capsys
):
    asyncio.run(run_import(scraper_of(imported()), SOURCE_URL, settings))
    before = rows(db_url, "id, version, content_hash")

    async def broken(url):
        raise TimeoutError("source is down")

    monkeypatch.setattr(importer, "scrape", broken)
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert importer.main(["--source", SOURCE_URL]) == 1
    assert "source is down" in capsys.readouterr().err
    assert rows(db_url, "id, version, content_hash") == before


def test_main_prints_counts(monkeypatch, db_url, capsys):
    monkeypatch.setattr(importer, "scrape", scraper_of(imported()))
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert importer.main(["--source", SOURCE_URL]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == {"inserted": 4, "updated": 0, "unchanged": 0, "rejected": 0}


@pytest.mark.parametrize("via", ["flag", "env"])
def test_demo_key_reaches_the_scraper(monkeypatch, db_url, via):
    seen = []

    async def scrape(url, demo_key=None):
        seen.append(demo_key)
        return imported()

    monkeypatch.setattr(importer, "scrape", scrape)
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.delenv("IMPORT_DEMO_KEY", raising=False)
    args = ["--source", SOURCE_URL]
    if via == "flag":
        args += ["--demo-key", "k1"]
    else:
        monkeypatch.setenv("IMPORT_DEMO_KEY", "k1")
    assert importer.main(args) == 0
    assert seen == ["k1"]


# --- the app side ---


@pytest.fixture
async def repo(db_url):
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("TRUNCATE users, rate_limits RESTART IDENTITY CASCADE")
    repository = PostgresRepository(db_url)
    await repository.open()
    yield repository
    await repository.close()


async def test_store_serves_and_grades_an_imported_question(settings, repo, catalog):
    await run_import(scraper_of(imported()), SOURCE_URL, settings)
    # Leave the bundled bank without "frames", so the import is that skill's only question.
    bundled = Catalog([q for q in catalog.all() if q.skill != "frames"], catalog.datasets)
    store = CatalogStore(bundled, PostgresImportedQuestions(repo))
    grader = SqlGrader(bundled, SandboxRunner(timeout_s=5, concurrency=2))
    service = SessionService(store, repo, grader, Clock())
    user_id = await repo.upsert_github_user(1, "learner")

    session = await service.start(user_id, "frames")  # a skill only the import provides
    assert session.question_id == f"{PROVIDER}:demo-moving-average"
    assert "frames" in store.current.skills()
    public = (await service.question(user_id, session.question_id)).public()
    assert (public.source_url, public.license) == (SOURCE_URL, DEMO["license"])

    reference = store.current.get(session.question_id).reference_sql
    attempt = await service.submit_answer(
        user_id, session.id, uuid4(), session.question_id, session.question_version, reference
    )
    assert attempt.correct

    again = await service.start(user_id, "frames")
    wrong = await service.submit_answer(
        user_id, again.id, uuid4(), again.question_id, again.question_version, "SELECT 1"
    )
    assert not wrong.correct


async def test_another_instance_loads_an_import_it_has_not_seen(settings, repo, catalog):
    now = [0.0]
    store = CatalogStore(catalog, PostgresImportedQuestions(repo), clock=lambda: now[0])
    await store.refresh_if_stale()  # loaded before the import happened
    assert not store.current.has(f"{PROVIDER}:demo-next-login")
    await run_import(scraper_of(imported()), SOURCE_URL, settings)
    grader = SqlGrader(catalog, SandboxRunner(timeout_s=5, concurrency=2))
    service = SessionService(store, repo, grader)
    now[0] += 6  # past the forced-reload gap, still inside the normal TTL
    question = await service.question(1, f"{PROVIDER}:demo-next-login")  # a session points at it
    assert question.version == 1
