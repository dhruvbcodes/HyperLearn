"""Imported questions in Postgres. The app reads them; the importer is the only writer."""

import logging
from dataclasses import dataclass
from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from tutor.questions.catalog import Question
from tutor.storage import locks
from tutor.storage.postgres import PostgresRepository

log = logging.getLogger("tutor.catalog")

Outcome = Literal["inserted", "updated", "unchanged"]


class PostgresImportedQuestions:
    """Loads every imported question for `CatalogStore`."""

    def __init__(self, repo: PostgresRepository) -> None:
        self._repo = repo

    async def load_imported(self) -> list[Question]:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT id, version, payload FROM catalog_questions ORDER BY id"
            )
            rows = await cur.fetchall()
        questions: list[Question] = []
        for row in rows:
            try:
                # The row's version is authoritative; the payload copy may lag behind it.
                questions.append(
                    Question.model_validate({**row["payload"], "version": row["version"]})
                )
            except ValidationError:
                log.exception("skipping unreadable catalog row %s", row["id"])
        return questions


@dataclass(frozen=True)
class Candidate:
    """A validated question and the hash of its content, ready to store."""

    provider: str
    provider_id: str
    question: Question  # carries version 1; the stored version is decided by `upsert`
    content_hash: str


def lock_importers(conn: Connection[Any]) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (locks.CATALOG_IMPORT, locks.GLOBAL_KEY))


def upsert(conn: Connection[Any], item: Candidate) -> Outcome:
    """Insert, bump the version, or leave alone, by (provider, provider_id) and content hash."""
    row = conn.execute(
        "SELECT version, content_hash FROM catalog_questions "
        "WHERE provider = %s AND provider_id = %s FOR UPDATE",
        (item.provider, item.provider_id),
    ).fetchone()
    if row is None:
        write(conn, item, version=1, insert=True)
        return "inserted"
    version, stored_hash = row
    if stored_hash == item.content_hash:
        return "unchanged"
    write(conn, item, version=version + 1, insert=False)
    return "updated"


def write(conn: Connection[Any], item: Candidate, version: int, insert: bool) -> None:
    question = item.question.model_copy(update={"version": version})
    values = (
        question.id,
        item.provider,
        item.provider_id,
        version,
        item.content_hash,
        question.topic,
        question.skill,
        question.difficulty,
        question.prompt,
        question.grader_type,
        Jsonb(question.model_dump(mode="json")),
        question.source_url,
        question.license,
    )
    if insert:
        conn.execute(
            "INSERT INTO catalog_questions (id, provider, provider_id, version, content_hash, "
            "topic, skill, difficulty, prompt, grader_type, payload, source_url, license) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            values,
        )
        return
    conn.execute(
        "UPDATE catalog_questions SET version = %s, content_hash = %s, topic = %s, skill = %s, "
        "difficulty = %s, prompt = %s, grader_type = %s, payload = %s, source_url = %s, "
        "license = %s, updated_at = now() WHERE id = %s",
        (*values[3:], values[0]),
    )


def missing_from(conn: Connection[Any], provider: str, seen: set[str]) -> list[str]:
    """Provider ids stored earlier but absent from this run. Never deleted."""
    rows = conn.execute(
        "SELECT provider_id FROM catalog_questions WHERE provider = %s", (provider,)
    ).fetchall()
    return sorted(r[0] for r in rows if r[0] not in seen)
