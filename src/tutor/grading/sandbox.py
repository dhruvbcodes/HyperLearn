"""Runs ONE untrusted query. Executed as its own process: `python -I sandbox.py`.

Standard library only: isolated mode may not be able to import the rest of the app.
Protocol: JSON {"setup_sql", "query"} on stdin, JSON outcome on stdout.
"""

import json
import resource
import sqlite3
import sys
import time

MAX_QUERY_CHARS = 5_000
MAX_ROWS = 500
MAX_VALUE_BYTES = 10_000
MAX_COLUMNS = 64
MAX_RESULT_BYTES = 1_000_000  # serialised size of all rows; the parent caps stdout above this
QUERY_SECONDS = 2.0
CPU_SECONDS = 3
MEMORY_BYTES = 512 * 1024 * 1024


def apply_resource_limits() -> None:
    """OS-level backstop. The address-space limit is only enforceable on Linux."""
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))


ALLOWED_ACTIONS = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION})
DENIED_FUNCTIONS = frozenset({"load_extension", "readfile", "writefile", "edit"})
PROGRESS_INTERVAL = 1_000  # SQLite VM instructions between deadline checks


def authorize(
    action: int,
    arg1: str | None,
    arg2: str | None,
    db_name: str | None,
    source: str | None,
) -> int:
    """SQLite authorizer callback: return sqlite3.SQLITE_OK or sqlite3.SQLITE_DENY.

    Think: allowlist or blocklist? Which few action codes does a read-only query need?
    """
    if action not in ALLOWED_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in DENIED_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _result(status: str, message: str = "", columns=None, rows=None) -> dict:
    return {"status": status, "columns": columns or [], "rows": rows or [], "message": message}


def _json_safe(value):
    return value.hex() if isinstance(value, bytes) else value


def _build_database(setup_sql: str) -> sqlite3.Connection:
    """Trusted setup runs before any restriction is installed."""
    db = sqlite3.connect(":memory:")
    db.executescript(setup_sql)
    return db


def _restrict(db: sqlite3.Connection) -> None:
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
    db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, MAX_COLUMNS)
    db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    if hasattr(db, "enable_load_extension"):
        db.enable_load_extension(False)
    deadline = time.monotonic() + QUERY_SECONDS
    db.set_progress_handler(lambda: time.monotonic() > deadline, PROGRESS_INTERVAL)
    db.set_authorizer(authorize)


def _run_restricted(db: sqlite3.Connection, query: str) -> dict:
    try:
        cursor = db.execute(query)
        if cursor.description is None:
            return _result("rejected", "Only SELECT queries are allowed.")
        columns = [d[0] for d in cursor.description]
        rows = _fetch_bounded(cursor)
    except sqlite3.ProgrammingError as exc:
        return _result("rejected", f"Only a single SELECT statement is allowed ({exc}).")
    except sqlite3.DatabaseError as exc:
        return _classify_error(exc)
    if rows is None:
        return _result("too_large", "The result is too large.")
    return _result("ok", columns=columns, rows=rows)


def _fetch_bounded(cursor: sqlite3.Cursor) -> list[list] | None:
    """Rows as JSON-safe lists, or None once the row count or serialised size is exceeded.

    Size is tracked while fetching, so an oversized result is never fully built.
    """
    rows: list[list] = []
    size = 0
    while (row := cursor.fetchone()) is not None:
        if len(rows) == MAX_ROWS:
            return None
        safe = [_json_safe(v) for v in row]
        size += len(json.dumps(safe))
        if size > MAX_RESULT_BYTES:
            return None
        rows.append(safe)
    return rows


def _classify_error(exc: sqlite3.Error) -> dict:
    message = str(exc)
    lowered = message.lower()
    if "not authorized" in lowered:
        return _result("rejected", "That statement is not allowed.")
    if "interrupted" in lowered:
        return _result("timeout", "Query took too long.")
    if "too big" in lowered:
        return _result("too_large", "A value in the result is too large.")
    return _result("sql_error", message)


def execute_query(setup_sql: str, query: str) -> dict:
    """Build a fresh in-memory database, then run the learner's query under restrictions.

    `setup_sql` is trusted; `query` is hostile.
    Returns {"status", "columns", "rows", "message"} where status is a RunStatus value.
    Must never raise for anything the query does, and the result must survive json.dumps.
    """
    if len(query) > MAX_QUERY_CHARS:
        return _result("rejected", f"Query is longer than {MAX_QUERY_CHARS} characters.")
    if not query.strip():
        return _result("rejected", "Query is empty.")
    try:
        db = _build_database(setup_sql)
    except Exception as exc:  # noqa: BLE001 - trusted setup failure is our fault
        return _result("internal", f"Dataset setup failed: {exc}")
    try:
        _restrict(db)
        return _run_restricted(db, query)
    except Exception as exc:  # noqa: BLE001 - never let anything escape the sandbox
        return _result("internal", f"Unexpected error: {exc}")
    finally:
        db.close()


def main() -> None:
    apply_resource_limits()
    request = json.load(sys.stdin)
    json.dump(execute_query(request["setup_sql"], request["query"]), sys.stdout)


if __name__ == "__main__":
    main()
