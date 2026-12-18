from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tutor.grading.sandbox import MAX_QUERY_CHARS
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
    sql: str | None = Field(None, min_length=1, max_length=MAX_QUERY_CHARS)

    @model_validator(mode="after")
    def sql_matches_type(self) -> Self:
        if (self.type == "answer") != (self.sql is not None):
            raise ValueError("sql is required for answers and forbidden for hints")
        return self


class SessionResponse(BaseModel):
    id: UUID
    status: str
    hints_used: int
    next_action: Literal["answer_or_hint", "done"]
    question: PublicQuestion


class EventResponse(BaseModel):
    session: SessionResponse
    hint: str | None = None
    hint_level: int | None = None
    hints_total: int | None = None
    correct: bool | None = None
    feedback: str | None = None


class ReviewResponse(BaseModel):
    skill: str
    interval_days: int
    due_at: datetime


class UserResponse(BaseModel):
    login: str


class TokenRequest(StrictModel):
    name: str = Field(min_length=1, max_length=64)


class TokenResponse(BaseModel):
    name: str
    token: str
