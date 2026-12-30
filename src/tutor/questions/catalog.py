"""Question schema and the bundled question bank."""

import json
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Criterion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    description: str
    weight: float = Field(gt=0)
    critical: bool = False


class QuestionHead(BaseModel):
    """Fields every view of a question shares."""

    id: str
    version: int
    topic: str
    skill: str
    difficulty: str
    prompt: str
    grader_type: Literal["sql", "rubric"] = "sql"
    # Where an imported question came from. Bundled questions leave both empty.
    source_url: str | None = None
    license: str | None = None


class PublicQuestion(QuestionHead):
    """The only question fields that may leave the server."""

    criteria: list[str] = Field(default_factory=list)  # what a rubric answer is assessed on
    source_note: str | None = None  # path of the learner's note a generated question came from


class Question(QuestionHead):
    model_config = ConfigDict(extra="forbid", frozen=True)

    hints: tuple[str, ...]
    # SQL questions
    ordered: bool | None = None
    datasets: tuple[str, ...] = ()
    reference_sql: str | None = None
    # Rubric questions
    rubric: tuple[Criterion, ...] = ()
    reference_answer: str | None = None

    @model_validator(mode="after")
    def fields_match_grader(self) -> Self:
        if self.grader_type == "sql":
            if self.ordered is None or not self.datasets or not self.reference_sql:
                raise ValueError("sql questions need ordered, datasets and reference_sql")
            if self.rubric or self.reference_answer:
                raise ValueError("sql questions cannot have a rubric or reference_answer")
            return self
        if not self.rubric or not self.reference_answer:
            raise ValueError("rubric questions need a rubric and a reference_answer")
        if self.ordered is not None or self.datasets or self.reference_sql:
            raise ValueError("rubric questions cannot have sql fields")
        ids = [criterion.id for criterion in self.rubric]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate criterion id")
        return self

    def public(self) -> PublicQuestion:
        head = self.model_dump(include=set(QuestionHead.model_fields))
        return PublicQuestion(**head, criteria=[c.description for c in self.rubric])


class Catalog:
    def __init__(self, questions: list[Question], datasets: dict[str, str]) -> None:
        self._questions = {q.id: q for q in questions}
        if len(self._questions) != len(questions):
            raise ValueError("duplicate question id")
        missing = {name for q in questions for name in q.datasets} - datasets.keys()
        if missing:
            raise ValueError(f"unknown datasets: {sorted(missing)}")
        self.datasets = datasets
        topic_of: dict[str, str] = {}
        for q in questions:
            if topic_of.setdefault(q.skill, q.topic) != q.topic:
                raise ValueError(f"skill {q.skill!r} appears in more than one topic")

    @classmethod
    def load(cls, fixtures_dir: Path) -> "Catalog":
        raw = json.loads((fixtures_dir / "questions.json").read_text(encoding="utf-8"))
        datasets = {
            path.stem: path.read_text(encoding="utf-8")
            for path in (fixtures_dir / "datasets").glob("*.sql")
        }
        return cls([Question.model_validate(item) for item in raw], datasets)

    def get(self, question_id: str) -> Question:
        return self._questions[question_id]

    def has(self, question_id: str) -> bool:
        return question_id in self._questions

    def all(self) -> list[Question]:
        return list(self._questions.values())

    def skills(self) -> list[str]:
        return list(dict.fromkeys(q.skill for q in self._questions.values()))

    def topics(self) -> list[str]:
        return list(dict.fromkeys(q.topic for q in self._questions.values()))

    def skills_by_topic(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {topic: [] for topic in self.topics()}
        for q in self._questions.values():
            if q.skill not in grouped[q.topic]:
                grouped[q.topic].append(q.skill)
        return grouped

    def topic_of(self, skill: str) -> str:
        return next(q.topic for q in self._questions.values() if q.skill == skill)

    def by_skill(self, skill: str) -> list[Question]:
        return [q for q in self._questions.values() if q.skill == skill]

    def dataset_sql(self, name: str) -> str:
        return self.datasets[name]
