"""Where a learner stands on each skill. Pure: the caller supplies the data and the time."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from tutor.progress.scheduler import Review
from tutor.storage.models import Attempt


@dataclass(frozen=True)
class SkillProgress:
    topic: str
    skill: str
    attempts: int
    independent: int  # distinct questions solved with no hints
    last_attempt_at: datetime | None
    due_at: datetime | None
    due: bool


def summarize(
    skills_by_topic: Mapping[str, list[str]],
    attempts: Iterable[Attempt],
    reviews: Iterable[Review],
    now: datetime,
) -> list[SkillProgress]:
    """One row per catalog skill, in catalog order, practised or not."""
    by_skill: dict[str, list[Attempt]] = {}
    for attempt in attempts:
        by_skill.setdefault(attempt.skill, []).append(attempt)
    due_at = {review.skill: review.due_at for review in reviews}
    rows = []
    for topic, skills in skills_by_topic.items():
        for skill in skills:
            mine = by_skill.get(skill, [])
            solved = {a.question_id for a in mine if a.correct and a.hints_used == 0}
            when = due_at.get(skill)
            rows.append(
                SkillProgress(
                    topic=topic,
                    skill=skill,
                    attempts=len(mine),
                    independent=len(solved),
                    last_attempt_at=max((a.created_at for a in mine), default=None),
                    due_at=when,
                    due=when is not None and when <= now,
                )
            )
    return rows
