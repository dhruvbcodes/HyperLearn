"""The rows a learner may look at. Callers must only ever pass the visible dataset."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache

VISIBLE_DATASET = "visible"
MAX_ROWS = 50


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[str, ...]
    rows: tuple[tuple[int | float | str | None, ...], ...]


@lru_cache(maxsize=16)
def sample_tables(dataset_sql: str) -> tuple[Table, ...]:
    """Load trusted fixture SQL into a throwaway database and read it back.

    Synchronous on purpose: async callers run it in a thread.
    """
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(dataset_sql)
        names = db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
        ).fetchall()
        tables = []
        for (name,) in names:
            quoted = name.replace('"', '""')
            cursor = db.execute(f'SELECT * FROM "{quoted}" LIMIT ?', (MAX_ROWS,))  # noqa: S608
            columns = tuple(column[0] for column in cursor.description)
            tables.append(Table(name, columns, tuple(cursor.fetchall())))
    return tuple(tables)
