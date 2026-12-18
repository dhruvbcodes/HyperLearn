import json

import pytest

from tutor.grading.sandbox import MAX_QUERY_CHARS, execute_query

SETUP = "CREATE TABLE t (x INTEGER); INSERT INTO t VALUES (1), (2), (2);"
MANY_ROWS = """CREATE TABLE t (x INTEGER);
WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 1000)
INSERT INTO t SELECT i FROM n;"""


def test_window_query_runs():
    outcome = execute_query(SETUP, "SELECT x, RANK() OVER (ORDER BY x) AS r FROM t ORDER BY x")
    assert outcome["status"] == "ok"
    assert outcome["columns"] == ["x", "r"]
    assert outcome["rows"] == [[1, 1], [2, 2], [2, 2]]


def test_cte_is_allowed():
    outcome = execute_query(SETUP, "WITH a AS (SELECT x FROM t) SELECT COUNT(*) FROM a")
    assert outcome["rows"] == [[3]]


@pytest.mark.parametrize(
    "query",
    [
        "DROP TABLE t",
        "DELETE FROM t",
        "INSERT INTO t VALUES (9)",
        "UPDATE t SET x = 0",
        "CREATE TABLE u (y)",
        "ATTACH DATABASE 'other.db' AS other",
        "PRAGMA table_info(t)",
        "SELECT 1; DROP TABLE t",
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT * FROM n",
    ],
)
def test_dangerous_queries_rejected(query):
    assert execute_query(SETUP, query)["status"] == "rejected"


def test_extension_loading_fails():
    assert execute_query(SETUP, "SELECT load_extension('x')")["status"] != "ok"


@pytest.mark.parametrize("query", ["SELEC x FROM t", "SELECT nope FROM t"])
def test_learner_mistakes_are_sql_errors(query):
    outcome = execute_query(SETUP, query)
    assert outcome["status"] == "sql_error"
    assert outcome["message"]


@pytest.mark.parametrize("query", ["", "   ", "-- nothing here"])
def test_empty_query_is_not_ok(query):
    assert execute_query(SETUP, query)["status"] != "ok"


def test_too_many_rows():
    assert execute_query(MANY_ROWS, "SELECT x FROM t")["status"] == "too_large"


def test_overlong_query():
    query = "SELECT 1 " + " " * MAX_QUERY_CHARS
    assert execute_query(SETUP, query)["status"] != "ok"


def test_huge_value_fails_cleanly():
    assert execute_query(SETUP, "SELECT zeroblob(1000000000)")["status"] != "ok"


def test_slow_query_times_out():
    query = "SELECT COUNT(*) FROM t a, t b, t c, t d"
    assert execute_query(MANY_ROWS, query)["status"] == "timeout"


def test_blob_result_survives_json():
    json.dumps(execute_query(SETUP, "SELECT x'00ff'"))


WIDE = ", ".join(f"printf('%.*c', {{n}}, 'x') AS c{i}" for i in range(20))


def test_wide_result_is_too_large():
    query = f"SELECT {WIDE.format(n=9000)} FROM t a, t b, t c"
    assert execute_query(MANY_ROWS, query)["status"] == "too_large"


def test_oversized_value_is_too_large():
    query = f"SELECT {WIDE.format(n=99000)} FROM t a, t b"
    assert execute_query(MANY_ROWS, query)["status"] == "too_large"


def test_column_count_is_limited():
    columns = ", ".join(f"{i} AS c{i}" for i in range(65))
    assert execute_query(SETUP, f"SELECT {columns}")["status"] != "ok"
