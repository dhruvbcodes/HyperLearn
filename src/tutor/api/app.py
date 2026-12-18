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

from tutor.api.auth import default_http_client, dev_router
from tutor.api.auth import router as auth_router
from tutor.api.notes_routes import ExplainLimiter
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
from tutor.grading.router import GradingRouter
from tutor.grading.rubric import RubricGrader
from tutor.grading.runner import SandboxRunner
from tutor.grading.service import SqlGrader
from tutor.llm.explain import groq_llm_factory
from tutor.notes.repository import NotesRepository
from tutor.questions.catalog import Catalog
from tutor.retrieval.embeddings import Model2VecEmbedder
from tutor.storage.base import Repository
from tutor.storage.memory import InMemoryRepository
from tutor.storage.postgres import PostgresRepository
from tutor.workflow.checkpoint import Checkpointers, MemoryCheckpointers, PostgresCheckpointers
from tutor.workflow.errors import TutorError
from tutor.workflow.runner import TutorWorkflow
from tutor.workflow.sessions import SessionService

UI_DIR = Path(__file__).resolve().parents[1] / "ui"
SESSION_MAX_AGE_S = 7 * 24 * 3600


def build_repository(settings: Settings) -> Repository:
    if settings.database_url:
        return PostgresRepository(settings.database_url)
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
        if isinstance(repo, PostgresRepository):
            await repo.close()

    app = FastAPI(
        title="HyperLearn",
        lifespan=lifespan,
        docs_url="/docs" if settings.debug else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.debug else None,
    )

    catalog = Catalog.load(settings.fixtures_dir)
    runner = SandboxRunner(
        timeout_s=settings.grader_timeout_s, concurrency=settings.grader_concurrency
    )
    app.state.settings = settings
    app.state.repo = repo
    app.state.http_client_factory = default_http_client
    # Notes need Postgres (pgvector); tests replace the embedder and LLM factory.
    app.state.notes = NotesRepository(repo) if isinstance(repo, PostgresRepository) else None
    app.state.embedder = Model2VecEmbedder()
    key = settings.groq_api_key.get_secret_value() if settings.groq_api_key else None
    app.state.llm_factory = groq_llm_factory(key, settings.groq_model, settings.llm_timeout_s)
    app.state.explain_limiter = ExplainLimiter(per_minute=10)
    app.state.service = SessionService(
        catalog,
        repo,
        # Looked up per call so a replaced app.state.llm_factory is honoured.
        GradingRouter(
            SqlGrader(catalog, runner),
            RubricGrader(lambda: app.state.llm_factory(), settings.llm_timeout_s + 5),
        ),
        answers_per_minute=settings.answers_per_minute,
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

    @app.exception_handler(NotImplementedError)
    async def not_implemented(_: Request, exc: NotImplementedError) -> JSONResponse:
        return JSONResponse({"detail": f"Not implemented yet. {exc}"}, 501)

    app.include_router(router)
    app.include_router(auth_router)
    app.include_router(notes_router)
    show_dev_login = settings.dev_login and settings.debug
    if show_dev_login:
        app.include_router(dev_router)
    app.mount("/static", StaticFiles(directory=UI_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=UI_DIR / "templates")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index(request: Request):
        context = {"topics": catalog.skills_by_topic(), "dev_login": show_dev_login}
        return templates.TemplateResponse(request, "index.html", context)

    return app
