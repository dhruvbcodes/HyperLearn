"""Which model a user's request goes to, and what it costs them."""

from collections.abc import Callable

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


class LlmAccess:
    """Both arguments are looked up on every request, so replacing them takes effect."""

    def __init__(
        self,
        shared: Callable[[], LLM | None],
        budget: Callable[[], LlmBudget | None] = lambda: None,
    ) -> None:
        self._shared = shared
        self._budget = budget

    async def for_user(self, user_id: int) -> LLM | None:
        llm, budget = self._shared(), self._budget()
        if llm is None or budget is None:
            return llm
        return Budgeted(llm, budget, user_id)
