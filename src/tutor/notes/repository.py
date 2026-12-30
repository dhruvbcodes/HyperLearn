"""Postgres storage and hybrid search for synced notes. Every query is scoped by user_id."""

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal

from tutor.notes.chunking import Chunk
from tutor.notes.errors import QuotaExceeded
from tutor.notes.paths import validate_vault_name
from tutor.retrieval.fusion import rrf
from tutor.storage import locks
from tutor.storage.postgres import Conn, PostgresRepository

logger = logging.getLogger("tutor.notes")

SearchMode = Literal["keyword", "dense", "hybrid"]
MAX_VAULTS = 3
MAX_BLOB_BYTES = 20_000_000  # note text per user, all vaults
MAX_CHUNKS = 20_000
CANDIDATES = 20
EXCERPT_CHARS = 600


# A chunk is searchable only while some note of this user (and vault, if given) points at it.
LIVE_CHUNK = (
    "EXISTS (SELECT 1 FROM notes n WHERE n.user_id = %s AND n.hash = c.blob_hash "
    "AND (%s::bigint IS NULL OR n.vault_id = %s))"
)


# Natural-language questions rarely share every word with one chunk, so stems are OR-ed
# (websearch_to_tsquery would AND them). Lexemes are quoted; 'simple' avoids double stemming.
OR_QUERY = (
    "(SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS q "
    "FROM unnest(tsvector_to_array(to_tsvector('english', %s))) AS lexeme)"
)

# LIVE_CHUNK is a module constant, never user input.
KEYWORD_SQL = (
    "SELECT c.id FROM chunks c, " + OR_QUERY + " q "  # noqa: S608
    "WHERE c.user_id = %s AND c.tsv @@ q.q AND " + LIVE_CHUNK + " "
    "ORDER BY ts_rank_cd(c.tsv, q.q) DESC, c.id LIMIT %s"
)
DENSE_SQL = (
    "SELECT c.id FROM chunks c WHERE c.user_id = %s AND " + LIVE_CHUNK + " "  # noqa: S608
    "ORDER BY c.embedding <=> %s::vector, c.id LIMIT %s"
)


class IncompleteSync(Exception):
    """The manifest references content the server does not have. Nothing was changed."""


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    path: str
    heading: str
    excerpt: str
    score: float


def vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vector) + "]"


def excerpt_of(content: str) -> str:
    return content if len(content) <= EXCERPT_CHARS else content[: EXCERPT_CHARS - 1] + "…"


class NotesRepository:
    def __init__(self, repo: PostgresRepository) -> None:
        self._repo = repo

    async def get_or_create_vault(self, user_id: int, name: str) -> int:
        validate_vault_name(name)
        async with self._repo.connection() as conn:
            await lock_user(conn, user_id)  # keeps the vault count exact under concurrency
            cur = await conn.execute(
                "SELECT id FROM vaults WHERE user_id = %s AND name = %s", (user_id, name)
            )
            row = await cur.fetchone()
            if row is not None:
                return row["id"]
            cur = await conn.execute(
                "SELECT count(*) AS n FROM vaults WHERE user_id = %s", (user_id,)
            )
            counted = await cur.fetchone()
            if counted is not None and counted["n"] >= MAX_VAULTS:
                raise QuotaExceeded(f"At most {MAX_VAULTS} vaults per account")
            cur = await conn.execute(
                "INSERT INTO vaults (user_id, name) VALUES (%s, %s) RETURNING id", (user_id, name)
            )
            created = await cur.fetchone()
        if created is None:
            raise RuntimeError("vault insert returned no row")
        return created["id"]

    async def find_vault(self, user_id: int, name: str) -> int | None:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM vaults WHERE user_id = %s AND name = %s", (user_id, name)
            )
            row = await cur.fetchone()
        return row["id"] if row else None

    async def list_vaults(self, user_id: int) -> list[tuple[str, int]]:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT v.name, count(n.path) AS notes FROM vaults v "
                "LEFT JOIN notes n ON n.vault_id = v.id WHERE v.user_id = %s "
                "GROUP BY v.id ORDER BY v.name",
                (user_id,),
            )
            return [(row["name"], row["notes"]) for row in await cur.fetchall()]

    async def note_paths(self, user_id: int, vault_id: int) -> list[str]:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT path FROM notes WHERE user_id = %s AND vault_id = %s", (user_id, vault_id)
            )
            return [row["path"] for row in await cur.fetchall()]

    async def missing_blobs(self, user_id: int, hashes: set[str]) -> set[str]:
        if not hashes:
            return set()
        async with self._repo.connection() as conn:
            have = await existing_hashes(conn, user_id, hashes)
        return hashes - have

    async def purge_stale_blobs(self, user_id: int) -> None:
        """Drop this user's uploads that no commit ever claimed (older than an hour)."""
        async with self._repo.connection() as conn:
            await lock_user(conn, user_id)
            await delete_orphans(conn, user_id, [])

    async def store_blob(
        self,
        user_id: int,
        blob_hash: str,
        chunks: list[Chunk],
        embeddings: list[list[float]],
        size_bytes: int,
    ) -> None:
        """Blob and chunks land together or not at all. Re-storing a known blob is a no-op.

        Raises QuotaExceeded, storing nothing, when the user's notes would outgrow their share.
        """
        if len(chunks) != len(embeddings):
            raise ValueError("one embedding per chunk")
        async with self._repo.connection() as conn:
            await lock_user(conn, user_id)  # keeps the quota sums exact under concurrency
            cur = await conn.execute(
                "INSERT INTO note_blobs (user_id, hash, bytes) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING hash",
                (user_id, blob_hash, size_bytes),
            )
            if await cur.fetchone() is None:
                return  # already stored; its chunks exist
            await check_quota(conn, user_id, len(chunks))
            async with conn.cursor() as batch:
                await batch.executemany(
                    "INSERT INTO chunks (user_id, blob_hash, ordinal, heading, content, embedding) "
                    "VALUES (%s, %s, %s, %s, %s, %s::vector)",
                    [
                        (user_id, blob_hash, c.ordinal, c.heading, c.content, vector_literal(e))
                        for c, e in zip(chunks, embeddings, strict=True)
                    ],
                )

    async def commit_manifest(
        self, user_id: int, vault_id: int, manifest: dict[str, str]
    ) -> dict[str, int]:
        """Atomically make the vault match the manifest. All-or-nothing."""
        async with self._repo.connection() as conn:
            # One commit at a time per user, so orphan cleanup cannot race a concurrent commit.
            await lock_user(conn, user_id)
            have = await existing_hashes(conn, user_id, set(manifest.values()))
            if set(manifest.values()) - have:
                raise IncompleteSync
            cur = await conn.execute(
                "SELECT path, hash FROM notes WHERE vault_id = %s AND user_id = %s",
                (vault_id, user_id),
            )
            current = {row["path"]: row["hash"] for row in await cur.fetchall()}
            changed = [(p, h) for p, h in manifest.items() if current.get(p) != h]
            async with conn.cursor() as batch:
                await batch.executemany(
                    "INSERT INTO notes (vault_id, user_id, path, hash) VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (vault_id, path) DO UPDATE "
                    "SET hash = EXCLUDED.hash, updated_at = now()",
                    [(vault_id, user_id, path, blob_hash) for path, blob_hash in changed],
                )
            gone = [p for p in current if p not in manifest]
            await conn.execute(
                "DELETE FROM notes WHERE vault_id = %s AND path = ANY(%s)", (vault_id, gone)
            )
            dropped = [current[p] for p in gone] + [current[p] for p, _ in changed if p in current]
            await delete_orphans(conn, user_id, dropped)
        counts = {
            "added": sum(1 for p, _ in changed if p not in current),
            "updated": sum(1 for p, _ in changed if p in current),
            "deleted": len(gone),
        }
        counts["unchanged"] = len(manifest) - counts["added"] - counts["updated"]
        return counts

    async def search(
        self,
        user_id: int,
        vault_id: int | None,
        query: str,
        query_embedding: list[float] | None,
        k: int = 5,
        mode: SearchMode = "hybrid",
    ) -> list[Hit]:
        """Keyword and vector rankings run concurrently on two connections, then are fused."""
        jobs = []
        if mode in ("keyword", "hybrid"):
            jobs.append(self._rank_keyword(user_id, vault_id, query))
        if mode in ("dense", "hybrid"):
            if query_embedding is None:
                raise ValueError("dense search needs a query embedding")
            jobs.append(self._rank_dense(user_id, vault_id, query_embedding))
        rankings = await asyncio.gather(*jobs)
        fused = rrf(list(rankings))[:k]
        return await self._hydrate(user_id, vault_id, fused)

    async def _rank_keyword(self, user_id: int, vault_id: int | None, query: str) -> list[int]:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                KEYWORD_SQL,
                (query, user_id, user_id, vault_id, vault_id, CANDIDATES),
            )
            return [row["id"] for row in await cur.fetchall()]

    async def _rank_dense(
        self, user_id: int, vault_id: int | None, embedding: list[float]
    ) -> list[int]:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                DENSE_SQL,
                (user_id, user_id, vault_id, vault_id, vector_literal(embedding), CANDIDATES),
            )
            return [row["id"] for row in await cur.fetchall()]

    async def _hydrate(
        self, user_id: int, vault_id: int | None, fused: list[tuple[int, float]]
    ) -> list[Hit]:
        if not fused:
            return []
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT c.id, c.heading, c.content, (SELECT min(n.path) FROM notes n "
                "WHERE n.user_id = c.user_id AND n.hash = c.blob_hash "
                "AND (%s::bigint IS NULL OR n.vault_id = %s)) AS path "
                "FROM chunks c WHERE c.user_id = %s AND c.id = ANY(%s)",
                (vault_id, vault_id, user_id, [chunk_id for chunk_id, _ in fused]),
            )
            rows = {row["id"]: row for row in await cur.fetchall()}
        return [
            Hit(i, rows[i]["path"], rows[i]["heading"], excerpt_of(rows[i]["content"]), score)
            for i, score in fused
            if i in rows and rows[i]["path"] is not None
        ]


async def lock_user(conn: Conn, user_id: int) -> None:
    """One writer at a time per user: commits, uploads and quota checks never interleave."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(%s, %s)", (locks.USER_NOTES_COMMIT, locks.user_key(user_id))
    )


async def check_quota(conn: Conn, user_id: int, new_chunks: int) -> None:
    """Called after the new blob row is inserted, so its bytes are already in the sum."""
    cur = await conn.execute(
        "SELECT coalesce(sum(bytes), 0) AS total FROM note_blobs WHERE user_id = %s", (user_id,)
    )
    stored = await cur.fetchone()
    cur = await conn.execute("SELECT count(*) AS n FROM chunks WHERE user_id = %s", (user_id,))
    chunked = await cur.fetchone()
    if stored is not None and stored["total"] > MAX_BLOB_BYTES:
        raise QuotaExceeded(f"Notes are limited to {MAX_BLOB_BYTES // 1_000_000} MB per account")
    if chunked is not None and chunked["n"] + new_chunks > MAX_CHUNKS:
        raise QuotaExceeded(f"Notes are limited to {MAX_CHUNKS} chunks per account")


async def existing_hashes(conn: Conn, user_id: int, hashes: set[str]) -> set[str]:
    cur = await conn.execute(
        "SELECT hash FROM note_blobs WHERE user_id = %s AND hash = ANY(%s)",
        (user_id, list(hashes)),
    )
    return {row["hash"] for row in await cur.fetchall()}


async def delete_orphans(conn: Conn, user_id: int, candidates: list[str]) -> None:
    """Drop blobs no note references: the ones just released, plus stale abandoned uploads."""
    await conn.execute(
        "DELETE FROM note_blobs b WHERE b.user_id = %s "
        "AND (b.hash = ANY(%s) OR b.created_at < now() - interval '1 hour') "  # stale uploads
        "AND NOT EXISTS (SELECT 1 FROM notes n WHERE n.user_id = b.user_id AND n.hash = b.hash)",
        (user_id, candidates),
    )
