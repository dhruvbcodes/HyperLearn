import pytest

from tutor.grading.runner import SandboxRunner
from tutor.grading.service import SqlGrader


@pytest.fixture
def grader(catalog):
    return SqlGrader(catalog, SandboxRunner(timeout_s=5, concurrency=4))


async def test_every_reference_query_is_correct(grader, catalog):
    for question in catalog.all():
        if question.grader_type == "sql":
            assert (await grader.grade(question, question.reference_sql)).correct, question.id


async def test_wrong_ranking_function_is_incorrect(grader, catalog):
    question = catalog.get("ties-dense-rank")
    verdict = await grader.grade(question, question.reference_sql.replace("DENSE_RANK", "RANK"))
    assert not verdict.correct
    assert verdict.feedback


async def test_hardcoded_visible_answer_fails_without_leaking_hidden_rows(grader, catalog):
    question = catalog.get("ties-dense-rank")
    rows = [
        ("Asha", 150, 1),
        ("Ben", 150, 1),
        ("Elin", 140, 2),
        ("Cara", 130, 3),
        ("Femi", 120, 4),
        ("Gus", 120, 4),
        ("Dev", 110, 5),
        ("Hana", 100, 6),
    ]
    parts = [f"SELECT '{n}' AS name, {s} AS salary, {r} AS salary_rank" for n, s, r in rows]
    verdict = await grader.grade(question, " UNION ALL ".join(parts))
    assert not verdict.correct
    hidden_names = ["Ines", "Jai", "Kim", "Lev", "Nia", "Oto", "Pia"]
    assert not any(name in verdict.feedback for name in hidden_names)


async def test_syntax_error_is_explained(grader, catalog):
    verdict = await grader.grade(catalog.get("ties-dense-rank"), "SELEC oops")
    assert not verdict.correct
    assert "syntax" in verdict.feedback.lower()
