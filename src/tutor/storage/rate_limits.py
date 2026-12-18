"""Fixed-window rate limit arithmetic shared by every repository."""

import secrets
from datetime import UTC, datetime, timedelta

GLOBAL_USER_ID = 0  # budgets shared by everyone, such as the daily LLM calls
KEEP = timedelta(days=2)
PRUNE_ONE_IN = 100


def window_start(now: datetime, window_s: int) -> datetime:
    seconds = int(now.timestamp())
    return datetime.fromtimestamp(seconds - seconds % window_s, UTC)


def should_prune() -> bool:
    """Old windows are deleted on about 1% of hits, so no scheduler is needed."""
    return secrets.randbelow(PRUNE_ONE_IN) == 0
