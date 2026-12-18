"""`tutor-import`: refresh imported questions ahead of time, with provenance and dedupe.

scrape -> validate -> check the reference SQL in the sandbox -> upsert in one transaction.
Nothing is written unless at least one question survives, and nothing is ever deleted
(sessions may still point at a question the source has dropped).
"""

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import sys
from dataclasses import asdict, dataclass
from functools import partial
from urllib.parse import urlsplit

import psycopg
from pydantic import ValidationError

from tutor.config import Settings
from tutor.grading.models import RunStatus
from tutor.grading.runner import SandboxRunner
from tutor.questions.catalog import Catalog, Question
from tutor.questions.sources.playwright_demo import PROVIDER, scrape
from tutor.questions.sources.scraped import ImportedQuestion, Scraper
from tutor.storage.catalog_pg import Candidate, lock_importers, missing_from, upsert

log = logging.getLogger("tutor.import")

PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
DIFFICULTIES = {"easy", "medium", "hard"}
MAX_PROMPT_CHARS = 4_000
MAX_REFERENCE_CHARS = 4_000
MAX_HINTS = 5
MAX_HINT_CHARS = 500
MAX_LICENSE_CHARS = 100
SANDBOX_TIMEOUT_S = 5.0


class ImportFailed(Exception):
    """The run cannot produce a usable catalog update. The database was not touched."""


@dataclass(frozen=True)
class Counts:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: int = 0


def check(item: ImportedQuestion, datasets: set[str]) -> Question:
    """The question this item describes, or ValueError saying why not."""
    fields = {
        "provider_id": PROVIDER_ID.fullmatch(item.provider_id),
        "topic": SLUG.fullmatch(item.topic),
        "skill": SLUG.fullmatch(item.skill),
        "difficulty": item.difficulty in DIFFICULTIES,
        "prompt": 0 < len(item.prompt) <= MAX_PROMPT_CHARS,
        "reference_sql": 0 < len(item.reference_sql) <= MAX_REFERENCE_CHARS,
        "hints": 0 < len(item.hints) <= MAX_HINTS
        and all(0 < len(h) <= MAX_HINT_CHARS for h in item.hints),
        "datasets": bool(item.datasets) and set(item.datasets) <= datasets,
        "source_url": urlsplit(item.source_url).scheme in ("http", "https"),
        "license": 0 < len(item.license) <= MAX_LICENSE_CHARS,
    }
    bad = [name for name, ok in fields.items() if not ok]
    if bad:
        raise ValueError(f"invalid {', '.join(bad)}")
    try:
        return Question(
            id=f"{PROVIDER}:{item.provider_id}",
            version=1,
            topic=item.topic,
            skill=item.skill,
            difficulty=item.difficulty,
            prompt=item.prompt,
            grader_type="sql",
            hints=item.hints,
            ordered=item.ordered,
            datasets=item.datasets,
            reference_sql=item.reference_sql,
            source_url=item.source_url,
            license=item.license,
        )
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc


def content_hash(question: Question) -> str:
    content = question.model_dump(mode="json", exclude={"version"})
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


async def reference_runs(question: Question, catalog: Catalog, runner: SandboxRunner) -> bool:
    """The reference SQL must run cleanly on every dataset, or grading would blame learners."""
    assert question.reference_sql is not None  # noqa: S101 (sql question)
    outcomes = await asyncio.gather(
        *(runner.run(catalog.dataset_sql(n), question.reference_sql) for n in question.datasets)
    )
    return all(o.status is RunStatus.OK for o in outcomes)


async def prepare(
    scraper: Scraper, source_url: str, catalog: Catalog, runner: SandboxRunner
) -> tuple[list[Candidate], int]:
    """Valid, runnable, de-duplicated candidates, and how many items were rejected."""
    try:
        items = await scraper(source_url)
    except Exception as exc:
        raise ImportFailed(f"could not read {source_url}: {exc}") from exc
    candidates: list[Candidate] = []
    seen: set[str] = set()
    rejected = 0
    for item in items:
        try:
            if item.provider_id in seen:
                raise ValueError("duplicate provider_id in this source")
            question = check(item, set(catalog.datasets))
            if not await reference_runs(question, catalog, runner):
                raise ValueError("reference SQL does not run on every dataset")
        except ValueError as exc:
            log.warning("rejected %r: %s", item.provider_id, exc)
            rejected += 1
            continue
        seen.add(item.provider_id)
        candidates.append(Candidate(PROVIDER, item.provider_id, question, content_hash(question)))
    if not candidates:
        raise ImportFailed(f"no valid questions at {source_url} ({rejected} rejected)")
    return candidates, rejected


def store(database_url: str, candidates: list[Candidate], rejected: int, dry_run: bool) -> Counts:
    """All writes in one transaction. A dry run does the same work, then rolls it back."""
    with psycopg.connect(database_url, prepare_threshold=None) as conn:
        with conn.transaction(force_rollback=dry_run):
            lock_importers(conn)
            outcomes = [upsert(conn, c) for c in candidates]
            gone = missing_from(conn, PROVIDER, {c.provider_id for c in candidates})
    if gone:
        log.warning("no longer in the source, kept: %s", ", ".join(gone))
    return Counts(
        inserted=outcomes.count("inserted"),
        updated=outcomes.count("updated"),
        unchanged=outcomes.count("unchanged"),
        rejected=rejected,
    )


async def run_import(
    scraper: Scraper, source_url: str, settings: Settings, *, dry_run: bool = False
) -> Counts:
    url = settings.migration_url
    if url is None:
        raise ImportFailed("set DATABASE_URL (or DATABASE_URL_UNPOOLED)")
    catalog = Catalog.load(settings.fixtures_dir)
    runner = SandboxRunner(timeout_s=SANDBOX_TIMEOUT_S, concurrency=settings.grader_concurrency)
    candidates, rejected = await prepare(scraper, source_url, catalog, runner)
    return store(url, candidates, rejected, dry_run)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tutor-import", description=__doc__)
    parser.add_argument("--source", required=True, help="URL of the demo question page")
    parser.add_argument(
        "--demo-key",
        default=os.environ.get("IMPORT_DEMO_KEY"),
        help="X-Demo-Key for the demo page (default: $IMPORT_DEMO_KEY)",
    )
    parser.add_argument("--dry-run", action="store_true", help="do everything, then roll back")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        scraper = partial(scrape, demo_key=args.demo_key) if args.demo_key else scrape
        counts = asyncio.run(run_import(scraper, args.source, Settings(), dry_run=args.dry_run))
    except ImportFailed as exc:
        print(f"import failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(counts)))
    return 0
