"""Postgres storage for decks and the note text they are made from. Every query names user_id."""

from psycopg.types.json import Jsonb

from tutor.decks.errors import DeckLimit, DeckNotFound, GenerationFailed, QuestionLimit
from tutor.decks.generate import prompt_key
from tutor.decks.models import Deck, DeckQuestion, DeckSummary, Draft, NoteChunk
from tutor.questions.catalog import Question
from tutor.storage import locks
from tutor.storage.postgres import Conn, PostgresRepository, Row

MAX_DECKS = 20
MAX_QUESTIONS = 200  # per user, across decks
MAX_SOURCE_ROWS = 100  # far more chunks than fit in one prompt

# A question is stale once no note of its owner has both its path and its content.
STALE = (
    "NOT EXISTS (SELECT 1 FROM notes n WHERE n.user_id = q.user_id "
    "AND n.path = q.source_path AND n.hash = q.source_hash)"
)
# STALE is a module constant, never user input.
QUESTION_SQL = f"SELECT q.payload, q.source_path, {STALE} AS stale FROM deck_questions q "  # noqa: S608


def to_question(row: Row) -> DeckQuestion:
    return DeckQuestion(Question.model_validate(row["payload"]), row["source_path"], row["stale"])


class DeckRepository:
    def __init__(self, repo: PostgresRepository) -> None:
        self._repo = repo

    async def require_room(self, user_id: int, *, new_deck: bool) -> None:
        """Refuse before spending a model call. `add` checks again, under the lock."""
        async with self._repo.connection() as conn:
            if new_deck and await count_decks(conn, user_id) >= MAX_DECKS:
                raise DeckLimit
            if await count_questions(conn, user_id) >= MAX_QUESTIONS:
                raise QuestionLimit

    async def get_deck(self, user_id: int, deck_id: str) -> Deck | None:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT id, label, vault, folder, topic FROM decks WHERE user_id = %s AND id = %s",
                (user_id, deck_id),
            )
            row = await cur.fetchone()
        return Deck(**row) if row else None

    async def prompts(self, user_id: int, deck_id: str) -> list[str]:
        async with self._repo.connection() as conn:
            return await fetch_prompts(conn, user_id, deck_id)

    async def add(self, user_id: int, deck: Deck, drafts: list[Draft], *, create: bool) -> int:
        """Store what fits, in one transaction and one writer per user. Returns how many."""
        async with self._repo.connection() as conn:
            await conn.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)", (locks.USER_DECKS, locks.user_key(user_id))
            )
            if create and await count_decks(conn, user_id) >= MAX_DECKS:
                raise DeckLimit
            room = MAX_QUESTIONS - await count_questions(conn, user_id)
            if room <= 0:
                raise QuestionLimit
            if create:
                await conn.execute(
                    "INSERT INTO decks (id, user_id, label, vault, folder, topic) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (deck.id, user_id, deck.label, deck.vault, deck.folder, deck.topic),
                )
            else:
                cur = await conn.execute(
                    "SELECT 1 FROM decks WHERE user_id = %s AND id = %s", (user_id, deck.id)
                )
                if await cur.fetchone() is None:
                    raise DeckNotFound  # deleted while the model was writing
                taken = {prompt_key(p) for p in await fetch_prompts(conn, user_id, deck.id)}
                drafts = [d for d in drafts if prompt_key(d.question.prompt) not in taken]
                if not drafts:
                    raise GenerationFailed
            kept = drafts[:room]
            for draft in kept:
                await conn.execute(
                    "INSERT INTO deck_questions "
                    "(id, deck_id, user_id, source_path, source_hash, payload) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        draft.question.id,
                        deck.id,
                        user_id,
                        draft.source_path,
                        draft.source_hash,
                        Jsonb(draft.question.model_dump(mode="json")),
                    ),
                )
        return len(kept)

    async def summaries(self, user_id: int) -> list[DeckSummary]:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT d.id, d.label, count(q.id) AS questions, "  # noqa: S608
                f"count(q.id) FILTER (WHERE {STALE}) AS stale "
                "FROM decks d LEFT JOIN deck_questions q ON q.deck_id = d.id "
                "AND q.user_id = d.user_id WHERE d.user_id = %s "
                "GROUP BY d.id ORDER BY d.created_at, d.id",
                (user_id,),
            )
            return [DeckSummary(**row) for row in await cur.fetchall()]

    async def delete(self, user_id: int, deck_id: str) -> bool:
        """Questions go with the deck, and so does its review. Attempts stay as history."""
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "DELETE FROM decks WHERE user_id = %s AND id = %s", (user_id, deck_id)
            )
            if cur.rowcount == 0:
                return False
            await conn.execute(
                "DELETE FROM reviews WHERE user_id = %s AND skill = %s", (user_id, deck_id)
            )
        return True

    # --- what sessions read ---

    async def skills(self, user_id: int) -> list[str]:
        return [deck.id for deck in await self.summaries(user_id) if deck.questions]

    async def questions(self, user_id: int, deck_id: str) -> list[DeckQuestion]:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                QUESTION_SQL + "WHERE q.user_id = %s AND q.deck_id = %s "
                "ORDER BY q.created_at, q.id",
                (user_id, deck_id),
            )
            return [to_question(row) for row in await cur.fetchall()]

    async def find(self, user_id: int, question_id: str) -> DeckQuestion | None:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                QUESTION_SQL + "WHERE q.user_id = %s AND q.id = %s", (user_id, question_id)
            )
            row = await cur.fetchone()
        return to_question(row) if row else None

    # --- source text ---

    async def folder_chunks(
        self, user_id: int, vault_id: int | None, folder: str
    ) -> list[NoteChunk]:
        """One chunk from every note, then a second from each, and so on. "" means everything.

        Which chunk a note gives first is random, so asking again reaches other parts of it.
        """
        prefix = f"{folder}/" if folder else ""
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT path, hash, heading, content FROM ("
                "SELECT n.path, n.hash, c.heading, c.content, row_number() OVER "
                "(PARTITION BY n.vault_id, n.path ORDER BY random()) AS turn "
                "FROM notes n JOIN chunks c ON c.user_id = n.user_id AND c.blob_hash = n.hash "
                "WHERE n.user_id = %s AND (%s::bigint IS NULL OR n.vault_id = %s) "
                "AND starts_with(n.path, %s)) spread ORDER BY turn, random() LIMIT %s",
                (user_id, vault_id, vault_id, prefix, MAX_SOURCE_ROWS),
            )
            return [NoteChunk(**row) for row in await cur.fetchall()]

    async def chunks(
        self, user_id: int, vault_id: int | None, chunk_ids: list[int]
    ) -> list[NoteChunk]:
        """Full text of search results, in the order given."""
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT DISTINCT ON (c.id) c.id, n.path, n.hash, c.heading, c.content "
                "FROM chunks c JOIN notes n ON n.user_id = c.user_id AND n.hash = c.blob_hash "
                "WHERE c.user_id = %s AND (%s::bigint IS NULL OR n.vault_id = %s) "
                "AND c.id = ANY(%s) ORDER BY c.id, n.path",
                (user_id, vault_id, vault_id, chunk_ids),
            )
            rows = {row["id"]: row for row in await cur.fetchall()}
        fields = ("path", "hash", "heading", "content")
        return [NoteChunk(*(rows[i][f] for f in fields)) for i in chunk_ids if i in rows]


async def fetch_prompts(conn: Conn, user_id: int, deck_id: str) -> list[str]:
    cur = await conn.execute(
        "SELECT payload->>'prompt' AS prompt FROM deck_questions "
        "WHERE user_id = %s AND deck_id = %s ORDER BY created_at, id",
        (user_id, deck_id),
    )
    return [row["prompt"] for row in await cur.fetchall()]


async def count_decks(conn: Conn, user_id: int) -> int:
    cur = await conn.execute("SELECT count(*) AS n FROM decks WHERE user_id = %s", (user_id,))
    row = await cur.fetchone()
    return row["n"] if row else 0


async def count_questions(conn: Conn, user_id: int) -> int:
    cur = await conn.execute(
        "SELECT count(*) AS n FROM deck_questions WHERE user_id = %s", (user_id,)
    )
    row = await cur.fetchone()
    return row["n"] if row else 0
