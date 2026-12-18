"""What a scraper hands to the importer. Loose on purpose: the importer does the validating."""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel, ConfigDict


class ImportedQuestion(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider_id: str
    topic: str
    skill: str
    difficulty: str
    prompt: str
    ordered: bool
    datasets: tuple[str, ...]
    reference_sql: str
    hints: tuple[str, ...]
    source_url: str
    license: str


Scraper = Callable[[str], Awaitable[list[ImportedQuestion]]]
