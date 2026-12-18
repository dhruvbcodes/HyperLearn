from collections import Counter
from typing import Any

from tutor.grading.models import RunOutcome, Verdict

Row = tuple[Any, ...]


def _normalise(value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int | float):
        return round(float(value), 9)
    return value


def _normalise_rows(rows: list[list[Any]]) -> list[Row]:
    return [tuple(_normalise(v) for v in row) for row in rows]


def _wrong(feedback: str) -> Verdict:
    return Verdict(False, feedback)


def _compare_ordered(expected: list[Row], actual: list[Row]) -> Verdict:
    for number, (want, got) in enumerate(zip(expected, actual, strict=True), start=1):
        if want != got:
            if Counter(expected) == Counter(actual):
                return _wrong(
                    f"Right rows, wrong order: row {number} is not where it should be. "
                    "Check your ORDER BY."
                )
            return _wrong(f"Row {number} does not match the expected result.")
    return Verdict(True, "Correct: your result matches the expected result.")


def _compare_unordered(expected: list[Row], actual: list[Row]) -> Verdict:
    if Counter(expected) == Counter(actual):
        return Verdict(True, "Correct: your result matches the expected result.")
    return _wrong(
        "The rows differ from the expected result (check duplicates, ties and NULL handling)."
    )


def compare(expected: RunOutcome, actual: RunOutcome, *, ordered: bool) -> Verdict:
    """Decide whether two successful query results match.

    Rules:
    - Column names must match in order, ignoring case.
    - If `ordered`, rows must match position by position. Otherwise order is ignored,
      but how many times each row appears still matters.
    - Floats within 1e-9 are equal; 1 and 1.0 are equal; NULL only equals NULL.
    - Wrong answers get feedback naming the first concrete problem. The word "column",
      "row count" or "order" should appear when that is the problem.
    - Never dump the whole expected result into the feedback.
    """
    expected_cols = [c.lower() for c in expected.columns]
    actual_cols = [c.lower() for c in actual.columns]
    if expected_cols != actual_cols:
        return _wrong(
            f"Column mismatch: expected {len(expected_cols)} column(s) named "
            f"{', '.join(expected_cols)} in that order, got {', '.join(actual_cols) or 'none'}."
        )
    if len(expected.rows) != len(actual.rows):
        return _wrong(
            f"Wrong row count: expected {len(expected.rows)} row(s), got {len(actual.rows)}."
        )
    want, got = _normalise_rows(expected.rows), _normalise_rows(actual.rows)
    return _compare_ordered(want, got) if ordered else _compare_unordered(want, got)
