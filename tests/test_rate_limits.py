from datetime import UTC, datetime, timedelta

import pytest

from fakes import Clock
from notes_fakes import FakeLLM
from tutor.grading.rubric import RubricGrader
from tutor.llm.access import LlmAccess
from tutor.llm.budget import LlmBudget
from tutor.storage import rate_limits
from tutor.storage.memory import InMemoryRepository
from tutor.workflow.errors import GradingUnavailable, LlmBudgetExhausted

NOW = datetime(2026, 1, 1, 12, 0, 30, tzinfo=UTC)


def test_windows_are_aligned_to_the_clock():
    assert rate_limits.window_start(NOW, 60) == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert rate_limits.window_start(NOW, 86_400) == datetime(2026, 1, 1, tzinfo=UTC)


async def test_hits_stop_at_the_limit_and_reset_next_window():
    repo = InMemoryRepository()
    assert [await repo.hit(1, "b", 2, 60, NOW) for _ in range(3)] == [True, True, False]
    assert await repo.hit(2, "b", 2, 60, NOW)  # another user
    assert await repo.hit(1, "other", 2, 60, NOW)  # another bucket
    assert await repo.hit(1, "b", 2, 60, NOW + timedelta(seconds=60))


async def test_old_windows_are_pruned(monkeypatch):
    repo = InMemoryRepository()
    await repo.hit(1, "b", 2, 60, NOW)
    monkeypatch.setattr("tutor.storage.memory.should_prune", lambda: True)
    await repo.hit(1, "b", 2, 60, NOW + timedelta(days=3))
    assert len(repo._hits) == 1


async def test_budget_is_global_and_daily():
    clock = Clock()
    budget = LlmBudget(InMemoryRepository(), 2, clock)
    await budget.spend()
    await budget.spend()
    with pytest.raises(LlmBudgetExhausted):
        await budget.spend()
    clock.now += timedelta(days=1)
    await budget.spend()


async def test_exhausted_budget_stops_rubric_grading_before_the_model_is_called(catalog):
    budget = LlmBudget(InMemoryRepository(), 1)
    llm = FakeLLM(RuntimeError("must not be called"))
    grader = RubricGrader(LlmAccess(lambda: llm, lambda: budget))
    await budget.spend()
    with pytest.raises(GradingUnavailable):
        await grader.grade(catalog.get("rag-hybrid-retrieval"), "a long enough answer " * 3, 1)
    assert llm.prompts == []
