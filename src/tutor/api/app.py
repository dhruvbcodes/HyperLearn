from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from tutor.api.routes import router
from tutor.api.security import BodyLimitMiddleware, SecurityHeadersMiddleware
from tutor.config import Settings
from tutor.grading.runner import SandboxRunner
from tutor.grading.service import SqlGrader
from tutor.questions.catalog import Catalog
from tutor.storage.memory import InMemoryRepository
from tutor.workflow.errors import TutorError
from tutor.workflow.sessions import SessionService

UI_DIR = Path(__file__).resolve().parents[1] / "ui"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(
        title="HyperLearn",
        docs_url="/docs" if settings.debug else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.debug else None,
    )

    catalog = Catalog.load(settings.fixtures_dir)
    runner = SandboxRunner(
        timeout_s=settings.grader_timeout_s, concurrency=settings.grader_concurrency
    )
    app.state.service = SessionService(catalog, InMemoryRepository(), SqlGrader(catalog, runner))

    # The last middleware added runs first.
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_body_bytes)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(SecurityHeadersMiddleware)

    @app.exception_handler(TutorError)
    async def tutor_error(_: Request, exc: TutorError) -> JSONResponse:
        return JSONResponse({"detail": exc.message}, exc.status_code)

    @app.exception_handler(NotImplementedError)
    async def not_implemented(_: Request, exc: NotImplementedError) -> JSONResponse:
        return JSONResponse({"detail": f"Not implemented yet. {exc}"}, 501)

    app.include_router(router)
    app.mount("/static", StaticFiles(directory=UI_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=UI_DIR / "templates")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index(request: Request):
        return templates.TemplateResponse(request, "index.html", {"skills": catalog.skills()})

    return app
