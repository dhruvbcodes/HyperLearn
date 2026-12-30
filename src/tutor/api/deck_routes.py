"""Decks of questions made from the user's own notes."""

from dataclasses import asdict
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, field_validator, model_validator

from tutor.api.auth import CurrentUser
from tutor.api.limits import enforce
from tutor.api.schemas import StrictModel
from tutor.decks.errors import DeckNotFound
from tutor.decks.repository import DeckRepository
from tutor.decks.service import DeckService
from tutor.notes.errors import NotesUnavailable
from tutor.notes.paths import validate_note_path, validate_vault_name

router = APIRouter()

MAX_TOPIC_CHARS = 200


class DeckRequest(StrictModel):
    """A new deck from a folder or a topic, or `deck_id` alone to add to one."""

    vault: str | None = Field(None, max_length=64)
    folder: str | None = Field(None, max_length=500)
    topic: str | None = Field(None, max_length=MAX_TOPIC_CHARS)
    deck_id: str | None = Field(None, max_length=64)

    @field_validator("vault")
    @classmethod
    def valid_vault(cls, name: str | None) -> str | None:
        return None if name is None else validate_vault_name(name)

    @field_validator("folder")
    @classmethod
    def valid_folder(cls, folder: str | None) -> str | None:
        if folder:  # "" is the whole vault
            validate_note_path(f"{folder}/x.md")
        return folder

    @field_validator("topic")
    @classmethod
    def valid_topic(cls, topic: str | None) -> str | None:
        if topic is None:
            return None
        topic = " ".join(topic.split())
        if not topic or not topic.isprintable():
            raise ValueError("topic must be printable text")
        return topic

    @model_validator(mode="after")
    def one_source(self) -> Self:
        if self.deck_id is not None:
            if (self.vault, self.folder, self.topic) != (None, None, None):
                raise ValueError("deck_id goes alone")
        elif (self.folder is None) == (self.topic is None):
            raise ValueError("give either folder or topic")
        return self


def deck_repo(request: Request) -> DeckRepository:
    repo = request.app.state.decks
    if repo is None:
        raise NotesUnavailable
    return repo


Decks = Annotated[DeckRepository, Depends(deck_repo)]


@router.post("/decks", status_code=201)
async def make_deck(body: DeckRequest, request: Request, user: CurrentUser, decks: Decks) -> dict:
    state = request.app.state
    await enforce(request, user.id, "generate", state.settings.generate_per_minute)
    service = DeckService(decks, state.notes, state.embedder, state.llm_access)
    if body.deck_id is None:
        made = await service.create(user.id, vault=body.vault, folder=body.folder, topic=body.topic)
    else:
        deck = await decks.get_deck(user.id, body.deck_id)
        if deck is None:
            raise DeckNotFound
        made = await service.add_more(user.id, deck)
    return asdict(made)


@router.get("/decks")
async def list_decks(user: CurrentUser, decks: Decks) -> list[dict]:
    return [asdict(deck) for deck in await decks.summaries(user.id)]


@router.delete("/decks/{deck_id}", status_code=204)
async def delete_deck(deck_id: str, user: CurrentUser, decks: Decks) -> Response:
    if not await decks.delete(user.id, deck_id):
        raise DeckNotFound
    return Response(status_code=204)
