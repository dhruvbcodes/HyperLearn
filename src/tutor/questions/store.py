"""The catalog the app serves: bundled questions plus imported ones, as an immutable snapshot."""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Protocol

from tutor.questions.catalog import Catalog, Question

log = logging.getLogger("tutor.catalog")

TTL_S = 300.0  # how long a snapshot is trusted
RETRY_S = 30.0  # wait after a failed load before trying again
FORCE_GAP_S = 5.0  # least time between loads forced by an unknown question id


class ImportedSource(Protocol):
    async def load_imported(self) -> list[Question]: ...


def merge(bundled: Catalog, imported: list[Question]) -> Catalog:
    """Bundled questions win. Imported ones that clash or need unknown datasets are skipped."""
    taken = {q.id for q in bundled.all()}
    topic_of = {q.skill: q.topic for q in bundled.all()}
    accepted: list[Question] = []
    for question in imported:
        if question.id in taken:
            log.warning("skipping imported %s: id already in the catalog", question.id)
        elif not set(question.datasets) <= bundled.datasets.keys():
            log.warning("skipping imported %s: unknown dataset", question.id)
        elif topic_of.setdefault(question.skill, question.topic) != question.topic:
            log.warning("skipping imported %s: skill belongs to another topic", question.id)
        else:
            taken.add(question.id)
            accepted.append(question)
    return Catalog([*bundled.all(), *accepted], bundled.datasets)


class CatalogStore:
    """Readers use `current`, which is swapped atomically. A failed refresh keeps the old one."""

    def __init__(
        self,
        bundled: Catalog,
        source: ImportedSource | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.bundled = bundled
        self._source = source
        self._clock = clock
        self._current = bundled
        self._next_refresh = 0.0
        self._last_attempt = float("-inf")
        self._lock = asyncio.Lock()

    @property
    def current(self) -> Catalog:
        return self._current

    async def refresh_if_stale(self) -> None:
        if self._source is not None and self._clock() >= self._next_refresh:
            await self._reload(self._last_attempt)

    async def ensure(self, question_id: str) -> None:
        """Another instance may have served an import this one has not loaded yet."""
        if self._source is None or self._current.has(question_id):
            return
        if self._clock() - self._last_attempt >= FORCE_GAP_S:
            await self._reload(self._last_attempt)

    async def _reload(self, seen_attempt: float) -> None:
        assert self._source is not None  # noqa: S101 (callers check)
        async with self._lock:
            if self._last_attempt != seen_attempt:
                return  # a concurrent caller just reloaded
            now = self._last_attempt = self._clock()
            try:
                self._current = merge(self.bundled, await self._source.load_imported())
                self._next_refresh = now + TTL_S
            except Exception:
                log.exception("catalog refresh failed; keeping the previous snapshot")
                self._next_refresh = now + RETRY_S
