"""Every bundled SQL question: its reference is right, stable, and tells right from wrong."""

import random
import re
import sqlite3
from pathlib import Path

import pytest

from tutor.grading.models import RunStatus
from tutor.grading.runner import SandboxRunner
from tutor.grading.service import SqlGrader
from tutor.questions.catalog import Catalog

CATALOG = Catalog.load(Path(__file__).resolve().parents[1] / "fixtures")
SQL_QUESTIONS = [q for q in CATALOG.all() if q.grader_type == "sql"]
SQL_IDS = [q.id for q in SQL_QUESTIONS]
TABLES = ("employees", "sales", "logins")


def swap(question_id: str, old: str, new: str) -> str:
    """The reference query with one deliberate mistake in it."""
    sql = CATALOG.get(question_id).reference_sql
    assert old in sql, f"{question_id}: {old!r} is not in the reference"
    return sql.replace(old, new)


FULL_FRAME = "ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING"
CENTRED_FRAME = "ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING"
WEEK_WINDOW = "ORDER BY julianday(sale_date) RANGE BETWEEN 6 PRECEDING AND CURRENT ROW"

# Typical learner mistakes: (question id, what went wrong, query).
WRONG = [
    ("ties-dense-rank", "rank", swap("ties-dense-rank", "DENSE_RANK", "RANK")),
    ("ties-dense-rank", "row-number", swap("ties-dense-rank", "DENSE_RANK", "ROW_NUMBER")),
    ("ties-rank-skips", "dense-rank", swap("ties-rank-skips", "RANK()", "DENSE_RANK()")),
    ("partition-top-salaries", "rank", swap("partition-top-salaries", "DENSE_RANK", "RANK")),
    (
        "partition-top-salaries",
        "no-partition",
        swap("partition-top-salaries", "PARTITION BY department ", ""),
    ),
    (
        "partition-running-total",
        "no-partition",
        swap("partition-running-total", "PARTITION BY rep ", ""),
    ),
    (
        "partition-running-total",
        "grand-total",
        swap("partition-running-total", " ORDER BY sale_date)", ")"),
    ),
    (
        "gaps-days-since-login",
        "no-partition",
        swap("gaps-days-since-login", "PARTITION BY user_id ", ""),
    ),
    ("gaps-days-since-login", "lead", swap("gaps-days-since-login", "LAG(", "LEAD(")),
    (
        "gaps-login-streaks",
        "group-by-user-only",
        swap("gaps-login-streaks", "GROUP BY user_id, grp", "GROUP BY user_id"),
    ),
    (
        "gaps-login-streaks",
        "no-partition",
        swap("gaps-login-streaks", "PARTITION BY user_id ", ""),
    ),
    (
        "ties-top-three-places",
        "dense-rank",
        swap("ties-top-three-places", "RANK()", "DENSE_RANK()"),
    ),
    (
        "ties-top-three-places",
        "row-number",
        swap("ties-top-three-places", "RANK()", "ROW_NUMBER()"),
    ),
    (
        "ties-top-three-places",
        "limit",
        "SELECT name, salary FROM employees ORDER BY salary DESC, name LIMIT 3",
    ),
    (
        "ties-last-position",
        "rank",
        swap("ties-last-position", "COUNT(*) OVER", "RANK() OVER"),
    ),
    (
        "ties-last-position",
        "rows-frame",
        swap(
            "ties-last-position",
            "ORDER BY salary DESC)",
            "ORDER BY salary DESC ROWS UNBOUNDED PRECEDING)",
        ),
    ),
    (
        "partition-department-average",
        "no-partition",
        swap("partition-department-average", "PARTITION BY department", ""),
    ),
    (
        "partition-department-average",
        "running-average",
        swap(
            "partition-department-average",
            "PARTITION BY department",
            "PARTITION BY department ORDER BY salary",
        ),
    ),
    (
        "partition-median-salary",
        "mean",
        "SELECT department, ROUND(AVG(salary), 1) AS median_salary FROM employees "
        "GROUP BY department ORDER BY department",
    ),
    (
        "partition-median-salary",
        "distinct-salaries",
        swap(
            "partition-median-salary",
            "FROM employees) WHERE",
            "FROM (SELECT DISTINCT department, salary FROM employees)) WHERE",
        ),
    ),
    (
        "partition-median-salary",
        "one-middle-row",
        swap("partition-median-salary", "(n + 1) / 2, (n + 2) / 2", "(n + 1) / 2"),
    ),
    (
        "partition-median-salary",
        "integer-division",
        swap("partition-median-salary", "ROUND(AVG(salary), 1)", "SUM(salary) / COUNT(*)"),
    ),
    (
        "gaps-back-next-day",
        "no-partition",
        swap("gaps-back-next-day", "PARTITION BY user_id ", ""),
    ),
    (
        "gaps-back-next-day",
        "any-later-login",
        swap("gaps-back-next-day", "= date(login_date, '+1 day')", "IS NOT NULL"),
    ),
    (
        "gaps-back-next-day",
        "previous-day",
        swap("gaps-back-next-day", "'+1 day'", "'-1 day'").replace("LEAD(", "LAG("),
    ),
    ("gaps-visits", "no-missed-day-allowed", swap("gaps-visits", "<= 2", "<= 1")),
    (
        "gaps-visits",
        "no-partition-on-previous",
        swap(
            "gaps-visits",
            "LAG(login_date) OVER (PARTITION BY user_id ORDER BY",
            "LAG(login_date) OVER (ORDER BY",
        ),
    ),
    (
        "frames-share-of-total",
        "integer-division",
        swap("frames-share-of-total", "amount * 100.0", "amount * 100"),
    ),
    (
        "frames-share-of-total",
        "running-total",
        swap("frames-share-of-total", "OVER ()", "OVER (ORDER BY sale_date)"),
    ),
    (
        "frames-share-of-total",
        "per-rep",
        swap("frames-share-of-total", "OVER ()", "OVER (PARTITION BY rep)"),
    ),
    (
        "frames-centred-average",
        "default-frame",
        swap("frames-centred-average", f" {CENTRED_FRAME}", ""),
    ),
    (
        "frames-centred-average",
        "trailing",
        swap("frames-centred-average", CENTRED_FRAME, "ROWS 2 PRECEDING"),
    ),
    (
        "frames-centred-average",
        "per-rep",
        swap("frames-centred-average", "OVER (ORDER", "OVER (PARTITION BY rep ORDER"),
    ),
    (
        "frames-first-and-latest",
        "default-frame",
        swap("frames-first-and-latest", f" {FULL_FRAME}", ""),
    ),
    (
        "frames-first-and-latest",
        "no-partition",
        swap("frames-first-and-latest", "PARTITION BY rep ", ""),
    ),
    (
        "frames-first-and-latest",
        "min-max",
        "SELECT rep, sale_date, amount, MIN(amount) OVER (PARTITION BY rep) AS first_amount, "
        "MAX(amount) OVER (PARTITION BY rep) AS latest_amount FROM sales ORDER BY rep, sale_date",
    ),
    (
        "frames-seven-day-total",
        "seven-rows",
        swap(
            "frames-seven-day-total",
            WEEK_WINDOW,
            "ORDER BY sale_date ROWS BETWEEN 6 PRECEDING AND CURRENT ROW",
        ),
    ),
    ("frames-seven-day-total", "eight-days", swap("frames-seven-day-total", "6 PREC", "7 PREC")),
    (
        "frames-seven-day-total",
        "per-rep",
        swap("frames-seven-day-total", "OVER (ORDER", "OVER (PARTITION BY rep ORDER"),
    ),
    ("offsets-sale-change", "no-partition", swap("offsets-sale-change", "PARTITION BY rep ", "")),
    ("offsets-sale-change", "lead", swap("offsets-sale-change", "LAG(", "LEAD(")),
    (
        "offsets-sale-change",
        "zero-for-first",
        swap("offsets-sale-change", "LAG(amount)", "LAG(amount, 1, 0)"),
    ),
    (
        "offsets-two-logins-back",
        "no-partition",
        swap("offsets-two-logins-back", "PARTITION BY user_id ", ""),
    ),
    ("offsets-two-logins-back", "lead", swap("offsets-two-logins-back", "LAG(", "LEAD(")),
    (
        "offsets-two-logins-back",
        "same-offset-twice",
        swap("offsets-two-logins-back", "LAG(login_date, 2)", "LAG(login_date)"),
    ),
    (
        "offsets-next-sale-handover",
        "per-rep",
        swap("offsets-next-sale-handover", "OVER (ORDER", "OVER (PARTITION BY rep ORDER"),
    ),
    (
        "offsets-next-sale-handover",
        "previous-sale",
        swap("offsets-next-sale-handover", "LEAD(", "LAG("),
    ),
    (
        "offsets-next-higher-salary",
        "neighbouring-row",
        "SELECT name, department, salary, LAG(salary) OVER (PARTITION BY department "
        "ORDER BY salary DESC, name) AS next_higher_salary FROM employees "
        "ORDER BY department, salary DESC, name",
    ),
    (
        "offsets-next-higher-salary",
        "department-maximum",
        "SELECT name, department, salary, NULLIF(MAX(salary) OVER (PARTITION BY department), "
        "salary) AS next_higher_salary FROM employees ORDER BY department, salary DESC, name",
    ),
    (
        "offsets-next-higher-salary",
        "no-partition",
        swap("offsets-next-higher-salary", "PARTITION BY department ", ""),
    ),
]

# Correct answers written another way.
ALTERNATIVES = {
    "ties-top-three-places": (
        "SELECT e.name, e.salary FROM employees e WHERE (SELECT COUNT(*) FROM employees o "
        "WHERE o.salary > e.salary) < 3 ORDER BY e.salary DESC, e.name"
    ),
    "ties-last-position": (
        "SELECT e.name, e.salary, COUNT(*) AS position FROM employees e JOIN employees o "
        "ON o.salary >= e.salary GROUP BY e.id, e.name, e.salary ORDER BY position, e.name"
    ),
    "partition-median-salary": (
        "SELECT department, ROUND(AVG(salary), 1) AS median_salary FROM (SELECT department, "
        "salary, ROW_NUMBER() OVER (PARTITION BY department ORDER BY salary, id) AS up, "
        "ROW_NUMBER() OVER (PARTITION BY department ORDER BY salary DESC, id DESC) AS down "
        "FROM employees) WHERE ABS(up - down) <= 1 "
        "GROUP BY department ORDER BY department"
    ),
    "gaps-visits": (
        "WITH marked AS (SELECT l.user_id, l.login_date, (SELECT MAX(s.login_date) FROM logins s "
        "WHERE s.user_id = l.user_id AND s.login_date <= l.login_date AND NOT EXISTS "
        "(SELECT 1 FROM logins p WHERE p.user_id = s.user_id AND p.login_date < s.login_date "
        "AND p.login_date >= date(s.login_date, '-2 days'))) AS start FROM logins l) "
        "SELECT user_id, start AS visit_start, MAX(login_date) AS visit_end, COUNT(*) AS logins "
        "FROM marked GROUP BY user_id, start ORDER BY user_id, start"
    ),
    "frames-centred-average": (
        "SELECT sale_date, amount, ROUND((amount + COALESCE(LAG(amount) OVER w, 0) + "
        "COALESCE(LEAD(amount) OVER w, 0)) * 1.0 / (1 + (LAG(amount) OVER w IS NOT NULL) + "
        "(LEAD(amount) OVER w IS NOT NULL)), 2) AS smoothed FROM sales "
        "WINDOW w AS (ORDER BY sale_date) ORDER BY sale_date"
    ),
    "frames-first-and-latest": (
        "SELECT rep, sale_date, amount, FIRST_VALUE(amount) OVER (PARTITION BY rep ORDER BY "
        "sale_date) AS first_amount, FIRST_VALUE(amount) OVER (PARTITION BY rep ORDER BY "
        "sale_date DESC) AS latest_amount FROM sales ORDER BY rep, sale_date"
    ),
    "frames-seven-day-total": (
        "SELECT s.sale_date, s.rep, s.amount, SUM(o.amount) AS week_total FROM sales s "
        "JOIN sales o ON o.sale_date BETWEEN date(s.sale_date, '-6 days') AND s.sale_date "
        "GROUP BY s.id, s.sale_date, s.rep, s.amount ORDER BY s.sale_date"
    ),
    "offsets-next-higher-salary": (
        "SELECT name, department, salary, MIN(salary) OVER (PARTITION BY department ORDER BY "
        "salary RANGE BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING) AS next_higher_salary "
        "FROM employees ORDER BY department, salary DESC, name"
    ),
}


@pytest.fixture
def grader():
    return SqlGrader(CATALOG, SandboxRunner(timeout_s=5, concurrency=4))


def rows_of(setup_sql: str, query: str, *, reverse: bool = False) -> tuple[list[str], list[tuple]]:
    db = sqlite3.connect(":memory:")
    try:
        db.executescript(setup_sql)
        if reverse:
            db.execute("PRAGMA reverse_unordered_selects = ON")
        cursor = db.execute(query)
        return [d[0] for d in cursor.description], cursor.fetchall()
    finally:
        db.close()


def shuffled(setup_sql: str, seed: int) -> str:
    """The same data inserted in another order, so that surrogate ids and scan order change."""
    db = sqlite3.connect(":memory:")
    db.executescript(setup_sql)
    rng = random.Random(seed)  # noqa: S311 (test data order, not security)
    statements = [line for line in db.iterdump() if line.startswith("CREATE TABLE")]
    for table in TABLES:
        columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})") if r[1] != "id"]
        rows = db.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchall()
        rng.shuffle(rows)
        for row in rows:
            values = ", ".join(repr(v) for v in row)
            statements.append(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({values});")
    db.close()
    return "\n".join(statements)


def test_every_sql_question_has_a_wrong_query():
    assert {question_id for question_id, _, _ in WRONG} == set(SQL_IDS)


@pytest.mark.parametrize("question", SQL_QUESTIONS, ids=SQL_IDS)
async def test_reference_is_graded_correct(grader, question):
    verdict = await grader.grade(question, question.reference_sql)
    assert verdict.correct, verdict.feedback


@pytest.mark.parametrize("question", SQL_QUESTIONS, ids=SQL_IDS)
async def test_reference_returns_several_rows(grader, question):
    for name in question.datasets:
        outcome = await grader.runner.run(CATALOG.dataset_sql(name), question.reference_sql)
        assert outcome.status is RunStatus.OK, outcome.message
        assert len(outcome.rows) >= 2, name


@pytest.mark.parametrize("question", SQL_QUESTIONS, ids=SQL_IDS)
def test_reference_order_is_deterministic(question):
    """The outer ORDER BY keys are unique per row, and storage order does not matter."""
    assert question.ordered
    order_by = question.reference_sql.rsplit("ORDER BY ", 1)[1]
    keys = [re.sub(r"\s+(ASC|DESC)$", "", key.strip()) for key in order_by.split(",")]
    keys = [key.split(".")[-1] for key in keys]
    for name in question.datasets:
        setup = CATALOG.dataset_sql(name)
        columns, rows = rows_of(setup, question.reference_sql)
        positions = [columns.index(key) for key in keys]
        assert len({tuple(row[i] for i in positions) for row in rows}) == len(rows), name
        for seed in range(5):
            other = rows_of(shuffled(setup, seed), question.reference_sql, reverse=bool(seed % 2))
            assert other == (columns, rows), f"{name} seed {seed}"


@pytest.mark.parametrize(
    ("question_id", "query"),
    [(question_id, query) for question_id, _, query in WRONG],
    ids=[f"{question_id}-{mistake}" for question_id, mistake, _ in WRONG],
)
async def test_plausible_wrong_query_is_graded_incorrect(grader, question_id, query):
    question = CATALOG.get(question_id)
    # The mistake must be a wrong answer, not a query that fails to run.
    for name in question.datasets:
        outcome = await grader.runner.run(CATALOG.dataset_sql(name), query)
        assert outcome.status is RunStatus.OK, outcome.message
    assert not (await grader.grade(question, query)).correct


@pytest.mark.parametrize("question_id", list(ALTERNATIVES))
async def test_differently_written_answer_is_graded_correct(grader, question_id):
    verdict = await grader.grade(CATALOG.get(question_id), ALTERNATIVES[question_id])
    assert verdict.correct, verdict.feedback
