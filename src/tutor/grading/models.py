from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class RunStatus(StrEnum):
    OK = "ok"
    REJECTED = "rejected"  # statement we refuse to run
    SQL_ERROR = "sql_error"  # learner's mistake: syntax, unknown column...
    TIMEOUT = "timeout"
    TOO_LARGE = "too_large"
    INTERNAL = "internal"  # our fault


@dataclass(frozen=True)
class RunOutcome:
    status: RunStatus
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    message: str = ""


@dataclass(frozen=True)
class Verdict:
    correct: bool
    feedback: str
    details: dict[str, Any] | None = None  # per-criterion ratings for rubric grading
