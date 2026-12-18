"""A daily cap on LLM calls shared by every user and instance (the free tier is one pool)."""

from collections.abc import Callable
from datetime import UTC, datetime

from tutor.storage.base import Repository
from tutor.storage.rate_limits import GLOBAL_USER_ID
from tutor.workflow.errors import LlmBudgetExhausted

BUCKET = "llm-global"
DAY_S = 86_400


def utc_now() -> datetime:
    return datetime.now(UTC)


class LlmBudget:
    def __init__(
        self, repo: Repository, daily_calls: int, clock: Callable[[], datetime] = utc_now
    ) -> None:
        self._repo = repo
        self._daily_calls = daily_calls
        self._clock = clock

    async def spend(self) -> None:
        """Count one call. Raises LlmBudgetExhausted once today's calls are used up."""
        if not await self._repo.hit(
            GLOBAL_USER_ID, BUCKET, self._daily_calls, DAY_S, self._clock()
        ):
            raise LlmBudgetExhausted
