"""Daily caps on the shared LLM key: one for everybody (the free tier is one pool), one each."""

from collections.abc import Callable
from datetime import UTC, datetime

from tutor.storage.base import Repository
from tutor.storage.rate_limits import GLOBAL_USER_ID
from tutor.workflow.errors import LlmBudgetExhausted, UserLlmBudgetExhausted

BUCKET = "llm-global"
USER_BUCKET = "llm-user"
DAY_S = 86_400


def utc_now() -> datetime:
    return datetime.now(UTC)


class LlmBudget:
    def __init__(
        self,
        repo: Repository,
        daily_calls: int,
        clock: Callable[[], datetime] = utc_now,
        *,
        user_daily_calls: int = 20,
    ) -> None:
        self._repo = repo
        self._daily_calls = daily_calls
        self._user_daily_calls = user_daily_calls
        self._clock = clock

    async def spend(self, user_id: int | None = None) -> None:
        """Count one call against the user's cap (when given), then against the shared one.

        In that order, so a user over their own cap costs everyone else nothing.
        """
        if user_id is not None and not await self._repo.hit(
            user_id, USER_BUCKET, self._user_daily_calls, DAY_S, self._clock()
        ):
            raise UserLlmBudgetExhausted
        if not await self._repo.hit(
            GLOBAL_USER_ID, BUCKET, self._daily_calls, DAY_S, self._clock()
        ):
            raise LlmBudgetExhausted
