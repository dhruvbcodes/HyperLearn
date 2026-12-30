"""Who gets a model, and what a shared call costs."""

import pytest

from fakes import Clock
from notes_fakes import FakeLLM
from tutor.llm.access import LlmAccess
from tutor.llm.budget import LlmBudget
from tutor.llm.explain import ExplanationOut
from tutor.storage.memory import InMemoryRepository
from tutor.workflow.errors import LlmBudgetExhausted, UserLlmBudgetExhausted

OUT = ExplanationOut(answer="a", grounded=False, cited_ids=[])


async def call(access: LlmAccess, user_id: int):
    llm = await access.for_user(user_id)
    return await llm.structured("s", "u", ExplanationOut)


async def test_each_user_has_a_daily_cap_inside_the_global_one():
    budget = LlmBudget(InMemoryRepository(), 3, Clock(), user_daily_calls=2)
    model = FakeLLM(OUT)
    access = LlmAccess(lambda: model, lambda: budget)
    await call(access, 1)
    await call(access, 1)
    with pytest.raises(UserLlmBudgetExhausted, match="your"):
        await call(access, 1)
    await call(access, 2)  # the refusal cost the shared pool nothing
    with pytest.raises(LlmBudgetExhausted):
        await call(access, 3)
    assert len(model.prompts) == 3


async def test_nothing_is_spent_until_the_model_is_called_and_no_model_means_none():
    budget = LlmBudget(InMemoryRepository(), 1, user_daily_calls=1)
    access = LlmAccess(lambda: FakeLLM(OUT), lambda: budget)
    assert await access.for_user(1) is not None
    await call(access, 1)
    assert await LlmAccess(lambda: None).for_user(1) is None
