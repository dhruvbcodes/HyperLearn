from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tutor.grading.rubric import MAX_ANSWER_CHARS
from tutor.questions.catalog import PublicQuestion


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartSessionRequest(StrictModel):
    skill: str | None = Field(None, max_length=64)


class EventRequest(StrictModel):
    event_id: UUID
    type: Literal["hint", "answer"]
    question_id: str = Field(max_length=100)
    question_version: int = Field(ge=1)
    answer: str | None = Field(None, min_length=1, max_length=MAX_ANSWER_CHARS)
    sql: str | None = Field(None, min_length=1, max_length=MAX_ANSWER_CHARS)  # alias of answer

    @model_validator(mode="after")
    def answer_matches_type(self) -> Self:
        if self.answer is not None and self.sql is not None:
            raise ValueError("give answer or sql, not both")
        if (self.type == "answer") != (self.text is not None):
            raise ValueError("answer is required for answers and forbidden for hints")
        return self

    @property
    def text(self) -> str | None:
        return self.answer if self.answer is not None else self.sql


class SessionResponse(BaseModel):
    id: UUID
    status: str
    hints_used: int
    next_action: Literal["answer_or_hint", "done"]
    question: PublicQuestion
    source_changed: bool = False  # the note behind a generated question is not what it was


class EventResponse(BaseModel):
    session: SessionResponse
    hint: str | None = None
    hint_level: int | None = None
    hints_total: int | None = None
    correct: bool | None = None
    feedback: str | None = None
    details: dict[str, Any] | None = None


class ReviewResponse(BaseModel):
    skill: str
    interval_days: int
    due_at: datetime


class SkillProgressResponse(BaseModel):
    topic: str
    topic_label: str
    skill: str
    label: str
    attempts: int
    independent: int
    last_attempt_at: datetime | None
    due_at: datetime | None
    due: bool


class ProgressResponse(BaseModel):
    skills: list[SkillProgressResponse]
    due_count: int


class TableResponse(BaseModel):
    name: str
    columns: list[str]
    rows: list[list[int | float | str | None]]


class TablesResponse(BaseModel):
    tables: list[TableResponse]


class UserResponse(BaseModel):
    login: str


class TokenRequest(StrictModel):
    name: str = Field(min_length=1, max_length=64)


class TokenInfo(BaseModel):
    id: int
    name: str
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime


class TokenResponse(BaseModel):
    name: str
    token: str
