"""Question schema and the bundled question bank."""

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class PublicQuestion(BaseModel):
    """The only question fields that may leave the server."""

    id: str
    version: int
    topic: str
    skill: str
    difficulty: str
    prompt: str


class Question(PublicQuestion):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ordered: bool
    datasets: tuple[str, ...]
    hints: tuple[str, ...]
    reference_sql: str

    def public(self) -> PublicQuestion:
        return PublicQuestion(**self.model_dump(include=set(PublicQuestion.model_fields)))


class Catalog:
    def __init__(self, questions: list[Question], datasets: dict[str, str]) -> None:
        self._questions = {q.id: q for q in questions}
        if len(self._questions) != len(questions):
            raise ValueError("duplicate question id")
        missing = {name for q in questions for name in q.datasets} - datasets.keys()
        if missing:
            raise ValueError(f"unknown datasets: {sorted(missing)}")
        self._datasets = datasets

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

    def all(self) -> list[Question]:
        return list(self._questions.values())

    def skills(self) -> list[str]:
        return list(dict.fromkeys(q.skill for q in self._questions.values()))

    def by_skill(self, skill: str) -> list[Question]:
        return [q for q in self._questions.values() if q.skill == skill]

    def dataset_sql(self, name: str) -> str:
        return self._datasets[name]
