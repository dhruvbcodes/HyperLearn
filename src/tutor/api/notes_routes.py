"""Notes sync, search, cited explanations and the Review.md export."""

from collections import Counter
from dataclasses import asdict
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tutor.api.auth import CurrentUser
from tutor.api.limits import enforce
from tutor.decks.models import TOPIC
from tutor.llm.explain import LLM, explain
from tutor.notes.chunking import chunk_markdown
from tutor.notes.errors import (
    ExplainRateLimited,
    InvalidInput,
    NotesUnavailable,
    SyncIncomplete,
    VaultNotFound,
)
from tutor.notes.export import SkillSummary, one_line, render_review
from tutor.notes.paths import (
    MAX_NOTE_BYTES,
    content_hash,
    is_hash,
    validate_note_path,
    validate_vault_name,
)
from tutor.notes.repository import Hit, IncompleteSync, NotesRepository, SearchMode
from tutor.retrieval.embeddings import Embedder
from tutor.timing import stage
from tutor.workflow.sessions import SessionService

router = APIRouter()

MAX_MANIFEST = 5000
MAX_FILES_PER_REQUEST = 200
EMBED_BATCH = 64
EXPLAIN_HITS = 5


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Manifest(Strict):
    manifest: dict[str, str] = Field(max_length=MAX_MANIFEST)

    @field_validator("manifest")
    @classmethod
    def valid_entries(cls, manifest: dict[str, str]) -> dict[str, str]:
        for path, blob_hash in manifest.items():
            validate_note_path(path)
            if not is_hash(blob_hash):
                raise ValueError("hashes must be 64 lowercase hex characters")
        return manifest


class NoteFile(Strict):
    path: str
    content: str

    @field_validator("path")
    @classmethod
    def valid_path(cls, path: str) -> str:
        return validate_note_path(path)

    @field_validator("content")
    @classmethod
    def valid_content(cls, content: str) -> str:
        if "\x00" in content:
            raise ValueError("content contains NUL")
        if len(content.encode("utf-8")) > MAX_NOTE_BYTES:
            raise ValueError("note is larger than 256 KB")
        return content


class FilesRequest(Strict):
    files: list[NoteFile] = Field(max_length=MAX_FILES_PER_REQUEST)


class SearchRequest(Strict):
    query: str = Field(min_length=1, max_length=500)
    vault: str | None = None
    mode: SearchMode = "hybrid"
    k: int = Field(5, ge=1, le=20)


class ExplainRequest(Strict):
    query: str | None = Field(None, min_length=1, max_length=500)
    session_id: UUID | None = None
    vault: str | None = None

    @model_validator(mode="after")
    def one_source(self) -> Self:
        if (self.query is None) == (self.session_id is None):
            raise ValueError("give either query or session_id")
        return self


def notes_repo(request: Request) -> NotesRepository:
    repo = request.app.state.notes
    if repo is None:
        raise NotesUnavailable
    return repo


def get_service(request: Request) -> SessionService:
    return request.app.state.service


Notes = Annotated[NotesRepository, Depends(notes_repo)]
Service = Annotated[SessionService, Depends(get_service)]


def vault_name(name: str) -> str:
    try:
        return validate_vault_name(name)
    except ValueError as exc:
        raise InvalidInput(str(exc)) from None


async def resolve_vault(notes: NotesRepository, user_id: int, name: str | None) -> int | None:
    if name is None:
        return None
    vault_id = await notes.find_vault(user_id, vault_name(name))
    if vault_id is None:
        raise VaultNotFound
    return vault_id


async def find_hits(
    request: Request,
    notes: NotesRepository,
    user_id: int,
    vault_id: int | None,
    query: str,
    mode: SearchMode = "hybrid",
    k: int = 5,
) -> list[Hit]:
    embedding = None
    if mode != "keyword":
        embedder: Embedder = request.app.state.embedder
        with stage("embedding"):
            embedding = (await embedder.embed([query]))[0]
    with stage("retrieval"):
        return await notes.search(user_id, vault_id, query, embedding, k, mode)


@router.post("/vaults/{name}/sync/plan")
async def sync_plan(
    name: str, body: Manifest, user: CurrentUser, notes: Notes
) -> dict[str, list[str]]:
    vault_name(name)
    await notes.purge_stale_blobs(user.id)  # before the plan, so a purged upload is re-requested
    missing = await notes.missing_blobs(user.id, set(body.manifest.values()))
    return {"needed": sorted(p for p, h in body.manifest.items() if h in missing)}


@router.post("/vaults/{name}/sync/files")
async def sync_files(
    name: str, body: FilesRequest, request: Request, user: CurrentUser, notes: Notes
) -> dict[str, list[str]]:
    vault_name(name)
    await enforce(request, user.id, "sync", request.app.state.settings.sync_per_minute)
    embedder: Embedder = request.app.state.embedder
    # The server hashes the content itself; a client-sent hash is never trusted.
    unique = {content_hash(f.content): f.content for f in body.files}
    sizes = {h: len(text.encode("utf-8")) for h, text in unique.items()}
    chunked = {h: chunk_markdown(text) for h, text in unique.items()}
    flat = [(h, c) for h, chunks in chunked.items() for c in chunks]
    vectors: list[list[float]] = []
    for start in range(0, len(flat), EMBED_BATCH):
        batch = [f"{c.heading}\n{c.content}" for _, c in flat[start : start + EMBED_BATCH]]
        with stage("embedding"):
            vectors += await embedder.embed(batch)
    cursor = 0
    for blob_hash, chunks in chunked.items():
        vectors_of_blob = vectors[cursor : cursor + len(chunks)]
        await notes.store_blob(user.id, blob_hash, chunks, vectors_of_blob, sizes[blob_hash])
        cursor += len(chunks)
    return {"stored": sorted(chunked)}


@router.post("/vaults/{name}/sync/commit")
async def sync_commit(name: str, body: Manifest, user: CurrentUser, notes: Notes) -> dict:
    vault_id = await notes.get_or_create_vault(user.id, vault_name(name))
    try:
        return await notes.commit_manifest(user.id, vault_id, body.manifest)
    except IncompleteSync:
        raise SyncIncomplete from None


@router.get("/vaults")
async def list_vaults(user: CurrentUser, notes: Notes) -> list[dict]:
    return [{"name": n, "notes": count} for n, count in await notes.list_vaults(user.id)]


def folder_counts(paths: list[str]) -> list[dict]:
    """Every folder holding notes, counting those further down. "" is the whole vault."""
    counts: Counter[str] = Counter()
    for path in paths:
        parts = path.split("/")[:-1]
        counts.update("/".join(parts[:depth]) for depth in range(len(parts) + 1))
    return [{"folder": folder, "notes": counts[folder]} for folder in sorted(counts)]


@router.get("/vaults/{name}/folders")
async def list_folders(name: str, user: CurrentUser, notes: Notes) -> list[dict]:
    vault_id = await resolve_vault(notes, user.id, name)
    assert vault_id is not None  # noqa: S101 (a name was given)
    return folder_counts(await notes.note_paths(user.id, vault_id))


@router.post("/search")
async def search(body: SearchRequest, request: Request, user: CurrentUser, notes: Notes) -> dict:
    vault_id = await resolve_vault(notes, user.id, body.vault)
    hits = await find_hits(request, notes, user.id, vault_id, body.query, body.mode, body.k)
    return {"hits": [asdict(h) for h in hits]}


@router.post("/explain")
async def explain_route(
    body: ExplainRequest, request: Request, user: CurrentUser, notes: Notes, service: Service
) -> dict:
    query = body.query
    if body.session_id is not None:
        session = await service.get(user.id, body.session_id)
        query = (await service.question(user.id, session.question_id)).prompt[:500]
    assert query is not None  # noqa: S101 (validated: exactly one source)
    vault_id = await resolve_vault(notes, user.id, body.vault)
    llm: LLM | None = await request.app.state.llm_access.for_user(user.id)
    if llm is None:
        hits = await find_hits(request, notes, user.id, vault_id, query, k=EXPLAIN_HITS)
        citations = [asdict(h) for h in hits]
        return {
            "answer": None,
            "grounded": False,
            "citations": citations,
            "note": "LLM not configured",
        }
    settings = request.app.state.settings
    await enforce(request, user.id, "explain", settings.explain_per_minute, ExplainRateLimited())
    hits = await find_hits(request, notes, user.id, vault_id, query, k=EXPLAIN_HITS)
    result = await explain(query, hits, llm)
    return {
        "answer": result.answer,
        "grounded": result.grounded,
        "citations": [{"path": h.path, "heading": h.heading} for h in result.citations],
    }


@router.get("/reviews/export.md")
async def export_review(request: Request, user: CurrentUser, service: Service) -> PlainTextResponse:
    notes: NotesRepository | None = request.app.state.notes
    attempts = await service.repo.list_attempts(user.id)
    # skill -> (topic, heading, search words)
    seen: dict[str, tuple[str, str, str]] = {}
    await service.store.refresh_if_stale()
    for q in service.catalog.all():
        seen.setdefault(q.skill, (q.topic, q.skill, f"{q.skill} {q.topic.replace('-', ' ')}"))
    decks = request.app.state.decks
    for deck in await decks.summaries(user.id) if decks else []:
        seen[deck.id] = (TOPIC, one_line(deck.label), deck.label)
    items = []
    for skill, (topic, heading, query) in seen.items():
        review = await service.repo.get_review(user.id, skill)
        related: list[Hit] = []
        if notes is not None:
            related = await find_hits(request, notes, user.id, None, query, "keyword", 3)
        items.append(
            SkillSummary(
                skill=heading,
                topic=topic,
                attempts=[a for a in attempts if a.skill == skill],
                due_at=review.due_at if review else None,
                related=related,
            )
        )
    return PlainTextResponse(
        render_review(items),
        media_type="text/markdown",
        headers={"Content-Disposition": 'attachment; filename="Review.md"'},
    )
