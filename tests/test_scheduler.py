from datetime import UTC, datetime, timedelta

import pytest

from tutor.progress.scheduler import Review, next_review

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("previous_days", "correct", "hints", "expected"),
    [
        (None, False, 0, 1),
        (24, False, 0, 1),
        (None, True, 1, 2),
        (24, True, 2, 2),
        (None, True, 0, 3),
        (1, True, 0, 3),
        (3, True, 0, 6),
        (40, True, 0, 60),
    ],
)
def test_intervals(previous_days, correct, hints, expected):
    previous = None if previous_days is None else Review("ties", previous_days, NOW)
    review = next_review("ties", previous, correct=correct, hints_used=hints, now=NOW)
    assert review == Review("ties", expected, NOW + timedelta(days=expected))
