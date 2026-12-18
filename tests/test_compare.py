import pytest

from tutor.grading.compare import compare
from tutor.grading.models import RunOutcome, RunStatus


def result(columns, rows):
    return RunOutcome(RunStatus.OK, list(columns), [list(row) for row in rows])


EXPECTED = result(["name", "score"], [["a", 1], ["b", 2]])


@pytest.mark.parametrize(
    ("actual", "ordered"),
    [
        (result(["name", "score"], [["a", 1], ["b", 2]]), True),
        (result(["NAME", "Score"], [["a", 1.0], ["b", 2.0000000000001]]), True),
        (result(["name", "score"], [["b", 2], ["a", 1]]), False),
    ],
)
def test_matching_results(actual, ordered):
    assert compare(EXPECTED, actual, ordered=ordered).correct


@pytest.mark.parametrize(
    ("actual", "ordered", "word"),
    [
        (result(["name", "points"], [["a", 1], ["b", 2]]), True, "column"),
        (result(["name"], [["a"], ["b"]]), True, "column"),
        (result(["name", "score"], [["a", 1]]), True, "row count"),
        (result(["name", "score"], [["b", 2], ["a", 1]]), True, "order"),
    ],
)
def test_mismatches_name_the_problem(actual, ordered, word):
    verdict = compare(EXPECTED, actual, ordered=ordered)
    assert not verdict.correct
    assert word in verdict.feedback.lower()


def test_duplicate_counts_matter_when_unordered():
    expected = result(["x"], [[1], [1], [2]])
    actual = result(["x"], [[1], [2], [2]])
    assert not compare(expected, actual, ordered=False).correct


def test_null_is_not_zero():
    assert not compare(result(["x"], [[None]]), result(["x"], [[0]]), ordered=True).correct


def test_unordered_handles_nulls_and_mixed_types():
    expected = result(["x"], [[None], ["a"], [3]])
    actual = result(["x"], [[3], [None], ["a"]])
    assert compare(expected, actual, ordered=False).correct
