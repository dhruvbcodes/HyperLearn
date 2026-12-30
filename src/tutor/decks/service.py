"""Making a deck: check there is room, gather note text, ask the model, store what holds up.

No database connection is held while the model writes, which takes many seconds.
"""

from dataclasses import dataclass
from uuid import uuid4

from tutor.decks.errors import GenerationUnavailable, NotEnoughNotes
from tutor.decks.generate import enough, fit, generate
from tutor.decks.models import DECK_PREFIX, Deck, NoteChunk
from tutor.decks.repository import DeckRepository
from tutor.llm.access import LlmAccess
from tutor.notes.errors import VaultNotFound
from tutor.notes.repository import NotesRepository
from tutor.retrieval.embeddings import Embedder
from tutor.timing import stage

TOPIC_HITS = 20
MAX_LABEL_CHARS = 80


@dataclass(frozen=True)
class Made:
    id: str
    label: str
    added: int
    skipped: int


def label_for(vault: str | None, folder: str | None, topic: str | None) -> str:
    name = topic or (folder or "").rsplit("/", 1)[-1] or vault or "All notes"
    return name[:MAX_LABEL_CHARS]


class DeckService:
    def __init__(
        self,
        decks: DeckRepository,
        notes: NotesRepository,
        embedder: Embedder,
        access: LlmAccess,
    ) -> None:
        self._decks = decks
        self._notes = notes
        self._embedder = embedder
        self._access = access

    async def create(
        self, user_id: int, *, vault: str | None, folder: str | None, topic: str | None
    ) -> Made:
        label = label_for(vault, folder, topic)
        deck = Deck(f"{DECK_PREFIX}{uuid4().hex}", label, vault, folder, topic)
        return await self._fill(user_id, deck, create=True)

    async def add_more(self, user_id: int, deck: Deck) -> Made:
        return await self._fill(user_id, deck, create=False)

    async def _fill(self, user_id: int, deck: Deck, *, create: bool) -> Made:
        vault_id = None
        if deck.vault is not None:
            vault_id = await self._notes.find_vault(user_id, deck.vault)
            if vault_id is None:
                raise VaultNotFound
        await self._decks.require_room(user_id, new_deck=create)
        llm = await self._access.for_user(user_id)
        if llm is None:
            raise GenerationUnavailable
        chunks = fit(await self._source(user_id, vault_id, deck))
        if not enough(chunks):
            raise NotEnoughNotes
        existing = [] if create else await self._decks.prompts(user_id, deck.id)
        drafts, dropped = await generate(
            llm, chunks, deck_id=deck.id, topic=deck.topic, existing=existing
        )
        added = await self._decks.add(user_id, deck, drafts, create=create)
        return Made(deck.id, deck.label, added, dropped + len(drafts) - added)

    async def _source(self, user_id: int, vault_id: int | None, deck: Deck) -> list[NoteChunk]:
        if deck.topic is None:
            return await self._decks.folder_chunks(user_id, vault_id, deck.folder or "")
        with stage("embedding"):
            embedding = (await self._embedder.embed([deck.topic]))[0]
        with stage("retrieval"):
            hits = await self._notes.search(user_id, vault_id, deck.topic, embedding, TOPIC_HITS)
        return await self._decks.chunks(user_id, vault_id, [hit.chunk_id for hit in hits])
