import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Route

from tutor.api.auth import default_http_client, dev_router
from tutor.api.auth import router as auth_router
from tutor.api.deck_routes import router as deck_router
from tutor.api.demo import build_demo_router
from tutor.api.key_routes import router as key_router
from tutor.api.notes_routes import router as notes_router
from tutor.api.routes import router
from tutor.api.security import (
    SESSION_COOKIE,
    BodyLimitMiddleware,
    CsrfMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from tutor.config import Settings
from tutor.decks.repository import DeckRepository
from tutor.grading.router import GradingRouter
from tutor.grading.rubric import RubricGrader
from tutor.grading.runner import SandboxRunner
from tutor.grading.service import SqlGrader
from tutor.llm.access import LlmAccess
from tutor.llm.budget import LlmBudget
from tutor.llm.explain import groq_llm_factory
from tutor.llm.keys import KeyCipher, KeyRepository, OwnKeys
from tutor.notes.repository import NotesRepository
from tutor.questions.catalog import Catalog
from tutor.questions.labels import skill_label, topic_label
from tutor.questions.mcp_server import McpGateway
from tutor.questions.sources.base import FallbackQuestionSource, LocalQuestionSource, QuestionSource
from tutor.questions.sources.mcp_source import McpQuestionSource
from tutor.questions.store import CatalogStore
from tutor.retrieval.embeddings import Model2VecEmbedder
from tutor.storage.base import Repository
from tutor.storage.catalog_pg import PostgresImportedQuestions
from tutor.storage.memory import InMemoryRepository
from tutor.storage.postgres import PostgresRepository
from tutor.workflow.checkpoint import Checkpointers, MemoryCheckpointers, PostgresCheckpointers
from tutor.workflow.errors import TutorError
from tutor.workflow.runner import TutorWorkflow
from tutor.workflow.sessions import SessionService

UI_DIR = Path(__file__).resolve().parents[1] / "ui"
SESSION_MAX_AGE_S = 7 * 24 * 3600
# One shell for every page; router.js picks the view. Under /app/ because /progress is JSON.
PAGES = ("/", "/app/practice", "/app/notes", "/app/progress", "/app/settings")


def build_repository(settings: Settings) -> Repository:
    if settings.database_url:
        return PostgresRepository(settings.database_url, max_size=settings.db_pool_max)
    return InMemoryRepository()


def build_checkpointers(settings: Settings) -> Checkpointers:
    if settings.database_url:
        return PostgresCheckpointers(settings.database_url)
    return MemoryCheckpointers()


def session_secret(settings: Settings) -> str:
    if settings.secret_key is not None:
        return settings.secret_key.get_secret_value()
    if not settings.debug:
        raise RuntimeError("TUTOR_SECRET_KEY is required unless TUTOR_DEBUG is on")
    return secrets.token_urlsafe(32)  # debug only: sessions reset on every restart


def build_store(settings: Settings, repo: Repository) -> CatalogStore:
    bundled = Catalog.load(settings.fixtures_dir)
    if isinstance(repo, PostgresRepository):
        return CatalogStore(bundled, PostgresImportedQuestions(repo))
    return CatalogStore(bundled)


def build_own_keys(settings: Settings, repo: Repository) -> OwnKeys | None:
    """Keys live in Postgres. Without an encryption key none are accepted, but saved ones are
    still looked up, so their owners are told rather than switched to the shared model."""
    if not isinstance(repo, PostgresRepository):
        return None
    master = settings.key_encryption_bytes
    cipher = KeyCipher(master) if master else None
    return OwnKeys(KeyRepository(repo), cipher, settings.llm_timeout_s)


def build_question_source(settings: Settings, store: CatalogStore) -> QuestionSource:
    local = LocalQuestionSource(store)
    if settings.mcp_url and settings.mcp_token:
        mcp = McpQuestionSource(
            settings.mcp_url, settings.mcp_token.get_secret_value(), settings.mcp_timeout_s
        )
        return FallbackQuestionSource(mcp, local)
    return local


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    logging.basicConfig(level=logging.INFO)
    secret = session_secret(settings)
    repo = build_repository(settings)
    checkpointers = build_checkpointers(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if isinstance(repo, PostgresRepository):
            await repo.open()
        await app.state.workflow.open()
        yield
        await app.state.workflow.close()
        await app.state.mcp.close()
        if isinstance(repo, PostgresRepository):
            await repo.close()

    app = FastAPI(
        title="HyperLearn",
        lifespan=lifespan,
        docs_url="/docs" if settings.debug else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.debug else None,
    )

    store = build_store(settings, repo)
    runner = SandboxRunner(
        timeout_s=settings.grader_timeout_s, concurrency=settings.grader_concurrency
    )
    app.state.settings = settings
    app.state.repo = repo
    app.state.http_client_factory = default_http_client
    # Notes need Postgres (pgvector); tests replace the embedder and LLM factory.
    app.state.notes = NotesRepository(repo) if isinstance(repo, PostgresRepository) else None
    app.state.decks = DeckRepository(repo) if isinstance(repo, PostgresRepository) else None
    app.state.embedder = Model2VecEmbedder()
    key = settings.groq_api_key.get_secret_value() if settings.groq_api_key else None
    app.state.llm_factory = groq_llm_factory(key, settings.groq_model, settings.llm_timeout_s)
    app.state.llm_budget = LlmBudget(
        repo, settings.llm_daily_calls, user_daily_calls=settings.llm_user_daily_calls
    )
    # Looked up per call so a replaced app.state.llm_factory or llm_budget is honoured.
    app.state.keys = build_own_keys(settings, repo)
    own = {"own": app.state.keys.llm_for} if app.state.keys else {}
    app.state.llm_access = LlmAccess(
        lambda: app.state.llm_factory(), lambda: app.state.llm_budget, **own
    )
    app.state.service = SessionService(
        store,
        repo,
        GradingRouter(
            # Datasets are bundled; imported questions only reference them.
            SqlGrader(store.bundled, runner),
            RubricGrader(app.state.llm_access, settings.llm_timeout_s + 5),
        ),
        answers_per_minute=settings.answers_per_minute,
        source=build_question_source(settings, store),
        decks=app.state.decks,
    )
    app.state.workflow = TutorWorkflow(app.state.service, checkpointers)

    # The last middleware added runs first (outermost).
    app.add_middleware(
        BodyLimitMiddleware,
        max_bytes=settings.max_body_bytes,
        overrides={"/vaults/": 4_500_000},  # note uploads; every other route keeps the small cap
    )
    app.add_middleware(CsrfMiddleware)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie=SESSION_COOKIE,
        same_site="lax",
        https_only=not settings.debug,
        max_age=SESSION_MAX_AGE_S,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)

    @app.exception_handler(TutorError)
    async def tutor_error(_: Request, exc: TutorError) -> JSONResponse:
        return JSONResponse({"detail": exc.message}, exc.status_code)

    app.include_router(router)
    app.include_router(auth_router)
    app.include_router(notes_router)
    app.include_router(deck_router)
    app.include_router(key_router)
    app.state.mcp = McpGateway(store, repo)
    app.router.routes.append(Route("/mcp", app.state.mcp))
    show_dev_login = settings.dev_login and settings.debug
    if show_dev_login:
        app.include_router(dev_router)
    app.mount("/static", StaticFiles(directory=UI_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=UI_DIR / "templates")
    templates.env.globals.update(topic_label=topic_label, skill_label=skill_label)
    app.include_router(build_demo_router(settings.fixtures_dir, templates, settings.demo_key))

    async def index(request: Request):
        await store.refresh_if_stale()
        context = {
            "topics": store.current.skills_by_topic(),
            "dev_login": show_dev_login,
            # Both only stop the landing page flashing before the script knows who this is.
            "at_home": request.url.path == "/",
            "returning": "user_id" in request.session,
        }
        return templates.TemplateResponse(request, "index.html", context)

    for path in PAGES:
        app.add_api_route(path, index, response_class=HTMLResponse, include_in_schema=False)

    return app
