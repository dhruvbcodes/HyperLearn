"""Apply migrations/*.sql in name order. Safe to run concurrently and repeatedly."""

from pathlib import Path

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

from tutor.config import PROJECT_ROOT, Settings
from tutor.storage import locks

MIGRATIONS_DIR = PROJECT_ROOT / "migrations"

CREATE_TRACKING = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    name text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


def setup_checkpoints(url: str) -> None:
    """Create or upgrade LangGraph's checkpoint tables.

    Its setup uses CREATE INDEX CONCURRENTLY, so it cannot run inside a transaction;
    a session-level lock keeps two migrators from racing instead.
    """
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("SELECT pg_advisory_lock(%s, %s)", (locks.CHECKPOINT_SETUP, locks.GLOBAL_KEY))
        try:
            PostgresSaver(conn).setup()
        finally:
            conn.execute(
                "SELECT pg_advisory_unlock(%s, %s)", (locks.CHECKPOINT_SETUP, locks.GLOBAL_KEY)
            )


def apply_migrations(url: str, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Return the SQL files applied by this call. Checkpoint tables are set up after them."""
    applied: list[str] = []
    with psycopg.connect(url, autocommit=True) as conn:
        for path in sorted(directory.glob("*.sql")):
            with conn.transaction():  # one transaction per file; the lock drops at its end
                conn.execute(
                    "SELECT pg_advisory_xact_lock(%s, %s)", (locks.MIGRATIONS, locks.GLOBAL_KEY)
                )
                conn.execute(CREATE_TRACKING)
                done = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE name = %s", (path.name,)
                ).fetchone()
                if done:
                    continue
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
                applied.append(path.name)
    setup_checkpoints(url)
    return applied


def main() -> None:
    url = Settings().migration_url
    if url is None:
        raise SystemExit("Set DATABASE_URL (or DATABASE_URL_UNPOOLED) to run migrations")
    names = apply_migrations(url)
    print("Applied: " + (", ".join(names) or "nothing to do"))
