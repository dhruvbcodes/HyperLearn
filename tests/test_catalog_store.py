import asyncio

from tutor.questions.catalog import Catalog, Question
from tutor.questions.store import FORCE_GAP_S, RETRY_S, TTL_S, CatalogStore, merge


def sql_question(question_id="imp:a", skill="frames", topic="sql-window-functions", **changes):
    fields = {
        "id": question_id,
        "version": 1,
        "topic": topic,
        "skill": skill,
        "difficulty": "easy",
        "prompt": "p",
        "hints": ("h",),
        "ordered": True,
        "datasets": ("visible",),
        "reference_sql": "SELECT 1",
        "source_url": "http://x/y",
        "license": "CC BY 4.0",
    }
    return Question(**{**fields, **changes})


class FlakySource:
    def __init__(self, *loads):
        self.loads = list(loads)
        self.calls = 0

    async def load_imported(self):
        self.calls += 1
        result = self.loads.pop(0) if len(self.loads) > 1 else self.loads[0]
        if isinstance(result, Exception):
            raise result
        return result


class Time:
    now = 0.0

    def __call__(self):
        return self.now


def test_merge_adds_new_skills_and_keeps_provenance(catalog):
    merged = merge(catalog, [sql_question(), sql_question("imp:b", "brand-new", "new-topic")])
    assert merged.has("imp:a") and merged.has("ties-dense-rank")
    assert merged.skills_by_topic()["new-topic"] == ["brand-new"]
    assert merged.get("imp:a").public().license == "CC BY 4.0"
    assert catalog.get("ties-dense-rank").public().source_url is None  # bundled: no provenance


def test_merge_skips_clashes(catalog):
    clash = sql_question("ties-dense-rank")  # same id as a bundled question
    wrong_topic = sql_question("imp:t", skill="ties", topic="other-topic")
    no_dataset = sql_question("imp:d", datasets=("missing",))
    merged = merge(catalog, [clash, wrong_topic, no_dataset, sql_question("imp:ok")])
    assert merged.has("imp:ok")
    assert not merged.has("imp:t") and not merged.has("imp:d")
    assert merged.get("ties-dense-rank").prompt == catalog.get("ties-dense-rank").prompt


async def test_refresh_respects_ttl(catalog):
    clock, source = Time(), FlakySource([sql_question()])
    store = CatalogStore(catalog, source, clock)
    assert not store.current.has("imp:a")
    await store.refresh_if_stale()
    await store.refresh_if_stale()
    assert source.calls == 1 and store.current.has("imp:a")
    clock.now += TTL_S + 1
    await store.refresh_if_stale()
    assert source.calls == 2


async def test_failed_refresh_keeps_the_previous_snapshot(catalog):
    clock = Time()
    source = FlakySource([sql_question()], ConnectionError("db down"))
    store = CatalogStore(catalog, source, clock)
    await store.refresh_if_stale()
    first = store.current
    clock.now += TTL_S + 1
    await store.refresh_if_stale()  # fails, must not raise
    assert store.current is first and store.current.has("imp:a")
    await store.refresh_if_stale()  # retry is delayed, not every call
    assert source.calls == 2
    clock.now += RETRY_S + 1
    await store.refresh_if_stale()
    assert source.calls == 3


async def test_first_load_failure_serves_the_bundled_catalog(catalog):
    store = CatalogStore(catalog, FlakySource(ConnectionError("db down")), Time())
    await store.refresh_if_stale()
    assert store.current is catalog


async def test_ensure_loads_only_for_unknown_ids_and_not_too_often(catalog):
    clock, source = Time(), FlakySource([], [sql_question()])
    store = CatalogStore(catalog, source, clock)
    await store.refresh_if_stale()
    await store.ensure("ties-dense-rank")
    assert source.calls == 1  # known id: no load
    await store.ensure("imp:a")
    assert source.calls == 1  # unknown, but a load just happened
    clock.now += FORCE_GAP_S + 1
    await store.ensure("imp:a")
    assert source.calls == 2 and store.current.has("imp:a")
    await store.ensure("imp:missing")
    assert source.calls == 2  # throttled again


async def test_concurrent_refreshes_load_once(catalog):
    source = FlakySource([sql_question()])
    store = CatalogStore(catalog, source, Time())
    await asyncio.gather(*(store.refresh_if_stale() for _ in range(20)))
    assert source.calls == 1


async def test_without_a_source_the_catalog_is_bundled_only(catalog):
    store = CatalogStore(catalog)
    await store.refresh_if_stale()
    await store.ensure("anything")
    assert store.current is catalog and isinstance(store.current, Catalog)
