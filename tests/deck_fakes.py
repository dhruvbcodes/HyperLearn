"""A scripted model for deck generation and grading: it quotes whatever notes it was sent."""

import re

from tutor.decks.generate import GeneratedCriterion, GeneratedDeck, GeneratedQuestion
from tutor.grading.rubric import CriterionJudgement, RubricJudgement
from tutor.llm.explain import ExplanationOut

NOTE_RE = re.compile(r"<note id=(\d+) [^>]*>\n(.*?)\n</note>", re.DOTALL)


def notes_in(prompt: str) -> list[tuple[int, str]]:
    return [(int(number), body) for number, body in NOTE_RE.findall(prompt)]


def question(note_id: int, quote: str, prompt: str, **changes) -> GeneratedQuestion:
    values = {
        "note_id": note_id,
        "source_quote": quote,
        "prompt": prompt,
        "hints": ["Think about the order of things.", "Start from the definition."],
        "criteria": [
            GeneratedCriterion(description="Names the central idea", critical=True),
            GeneratedCriterion(description="Gives a concrete consequence", critical=False),
        ],
        "reference_answer": "SECRET-REFERENCE: the central idea and one consequence of it.",
        "difficulty": "medium",
    }
    return GeneratedQuestion(**{**values, **changes})


def questions_from(prompt: str, count: int, start: int = 0) -> list[GeneratedQuestion]:
    notes = notes_in(prompt)
    made = []
    for i in range(start, start + count):
        note_id, body = notes[i % len(notes)]
        made.append(question(note_id, body[:60], f"Explain idea number {i} from your notes."))
    return made


ANSWER = "The central idea is ordering, and a concrete consequence is that ties share a rank."


class DeckLLM:
    """`script(prompt)` overrides the questions; by default two new ones per call."""

    def __init__(self, script=None) -> None:
        self.script = script
        self.calls: list[tuple[str, str]] = []
        self.made = 0

    async def structured(self, system: str, user: str, schema: type):
        self.calls.append((system, user))
        if schema is ExplanationOut:
            return ExplanationOut(answer="a", grounded=False, cited_ids=[])
        if schema is RubricJudgement:
            return RubricJudgement(
                judgements=[
                    CriterionJudgement(criterion_id=c, rating="met", evidence=ANSWER, feedback="ok")
                    for c in ("c1", "c2")
                ]
            )
        assert schema is GeneratedDeck
        if self.script is not None:
            return GeneratedDeck(questions=self.script(user))
        made = questions_from(user, 2, start=self.made)
        self.made += 2
        return GeneratedDeck(questions=made)
