"""Apply migrations/*.sql in name order. Safe to run concurrently and repeatedly."""

from pathlib import Path

import psycopg

from tutor.config import PROJECT_ROOT, Settings

MIGRATIONS_DIR = PROJECT_ROOT / "migrations"
LOCK_ID = 727_001  # arbitrary constant shared by every migrator

CREATE_TRACKING = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    name text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


def apply_migrations(url: str, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Return the names applied by this call."""
    applied: list[str] = []
    with psycopg.connect(url, autocommit=True) as conn:
        for path in sorted(directory.glob("*.sql")):
            with conn.transaction():  # one transaction per file; the lock drops at its end
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
                conn.execute(CREATE_TRACKING)
                done = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE name = %s", (path.name,)
                ).fetchone()
                if done:
                    continue
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
                applied.append(path.name)
    return applied


def main() -> None:
    url = Settings().migration_url
    if url is None:
        raise SystemExit("Set DATABASE_URL (or DATABASE_URL_UNPOOLED) to run migrations")
    names = apply_migrations(url)
    print("Applied: " + (", ".join(names) or "nothing to do"))
