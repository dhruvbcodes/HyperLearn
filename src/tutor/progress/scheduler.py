from dataclasses import dataclass
from datetime import datetime, timedelta

MAX_INTERVAL_DAYS = 60


@dataclass(frozen=True)
class Review:
    skill: str
    interval_days: int
    due_at: datetime


def next_review(
    skill: str,
    previous: Review | None,
    *,
    correct: bool,
    hints_used: int,
    now: datetime,
) -> Review:
    """When should this skill come back?

    - Incorrect: 1 day.
    - Correct but hinted: 2 days.
    - Correct and independent: 3 days the first time; afterwards double the previous
      interval, never below 3 or above MAX_INTERVAL_DAYS.
    """
    if not correct:
        days = 1
    elif hints_used > 0:
        days = 2
    elif previous is None:
        days = 3
    else:
        days = min(max(previous.interval_days * 2, 3), MAX_INTERVAL_DAYS)
    return Review(skill, days, now + timedelta(days=days))
