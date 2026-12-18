"""Where the app asks for question candidates. Selection among them stays in the session service."""

import logging
from typing import Protocol

from tutor.questions.store import CatalogStore

log = logging.getLogger("tutor.sources")


class QuestionSource(Protocol):
    async def candidates(self, topic: str, skill: str) -> list[str]:
        """Ids of questions for this skill. Unknown ids are the caller's to ignore."""
        ...


class LocalQuestionSource:
    """Reads the in-process catalog snapshot directly."""

    def __init__(self, store: CatalogStore) -> None:
        self._store = store

    async def candidates(self, topic: str, skill: str) -> list[str]:
        return [q.id for q in self._store.current.by_skill(skill) if q.topic == topic]


class FallbackQuestionSource:
    """Any failure of the primary source (error, timeout) falls back, so sessions keep starting."""

    def __init__(self, primary: QuestionSource, fallback: QuestionSource) -> None:
        self._primary = primary
        self._fallback = fallback

    async def candidates(self, topic: str, skill: str) -> list[str]:
        try:
            return await self._primary.candidates(topic, skill)
        except Exception:
            log.exception("question source failed; using the local catalog")
            return await self._fallback.candidates(topic, skill)
