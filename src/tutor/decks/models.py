"""What a deck is, without the database."""

from dataclasses import dataclass

from tutor.questions.catalog import Question

TOPIC = "my-notes"
DECK_PREFIX = "deck-"
QUESTION_PREFIX = "gen-"


def is_deck_question(question_id: str) -> bool:
    return question_id.startswith(QUESTION_PREFIX)


@dataclass(frozen=True)
class Deck:
    """`folder` or `topic` is where its questions come from, so more can be added."""

    id: str
    label: str
    vault: str | None = None
    folder: str | None = None
    topic: str | None = None


@dataclass(frozen=True)
class DeckSummary:
    id: str
    label: str
    questions: int
    stale: int  # questions whose note has changed or gone since they were written


@dataclass(frozen=True)
class DeckQuestion:
    question: Question
    source_path: str
    stale: bool


@dataclass(frozen=True)
class NoteChunk:
    path: str
    hash: str
    heading: str
    content: str


@dataclass(frozen=True)
class Draft:
    """A checked question, not yet stored, and the note it came from."""

    question: Question
    source_path: str
    source_hash: str
