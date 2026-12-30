"""Which model a user's request goes to, and what it costs them."""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel

from tutor.llm.budget import LlmBudget
from tutor.llm.explain import LLM


class Budgeted:
    """The shared key: every call is counted just before it is made, never earlier."""

    def __init__(self, llm: LLM, budget: LlmBudget, user_id: int) -> None:
        self._llm = llm
        self._budget = budget
        self._user_id = user_id

    async def structured[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T:
        await self._budget.spend(self._user_id)
        return await self._llm.structured(system, user, schema)


async def no_own_key(user_id: int) -> LLM | None:
    return None


class LlmAccess:
    """The user's own model if they saved a key, else the shared one with its budgets.

    All arguments are looked up on every request, so replacing them takes effect.
    """

    def __init__(
        self,
        shared: Callable[[], LLM | None],
        budget: Callable[[], LlmBudget | None] = lambda: None,
        own: Callable[[int], Awaitable[LLM | None]] = no_own_key,
    ) -> None:
        self._shared = shared
        self._budget = budget
        self._own = own

    async def for_user(self, user_id: int) -> LLM | None:
        own = await self._own(user_id)
        if own is not None:
            return own  # their key, their bill: no shared budget
        llm, budget = self._shared(), self._budget()
        if llm is None or budget is None:
            return llm
        return Budgeted(llm, budget, user_id)
