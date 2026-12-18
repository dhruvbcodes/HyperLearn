"""Render the learner's progress as an Obsidian-friendly Markdown review file."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from tutor.notes.repository import Hit
from tutor.storage.models import Attempt


@dataclass(frozen=True)
class SkillSummary:
    skill: str
    topic: str
    attempts: list[Attempt]
    due_at: datetime | None
    related: list[Hit]


def one_line(text: str, limit: int = 160) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def wikilink(hit: Hit) -> str:
    """[[path#heading]]. Characters that would break the link syntax are dropped."""
    clean = lambda text: re.sub(r"[\[\]|#^]", "", text).strip()  # noqa: E731
    target = clean(hit.path.removesuffix(".md").replace("\n", " "))
    heading = clean(hit.heading.split(" > ")[-1])
    return f"[[{target}#{heading}]]" if heading else f"[[{target}]]"


def skill_section(item: SkillSummary) -> list[str]:
    lines = [f"## {item.skill}", ""]
    if not item.attempts:
        lines.append("- Not attempted yet")
    else:
        latest = max(item.attempts, key=lambda a: a.created_at)
        correct = sum(a.correct for a in item.attempts)
        hinted = sum(a.hints_used > 0 for a in item.attempts)
        lines += [
            f"- Attempts: {len(item.attempts)} ({correct} correct, {hinted} with hints)",
            f"- Last feedback: {one_line(latest.feedback)}",
        ]
    if item.due_at:
        lines.append(f"- Next review: {item.due_at.date().isoformat()}")
    if item.related:
        lines += ["", "Related notes:"] + [f"- {wikilink(hit)}" for hit in item.related]
    return lines + [""]


def render_review(items: list[SkillSummary], now: datetime | None = None) -> str:
    generated = (now or datetime.now(UTC)).date().isoformat()
    lines = ["# HyperLearn review", "", f"Generated {generated}", ""]
    for item in items:
        lines += skill_section(item)
    return "\n".join(lines)
