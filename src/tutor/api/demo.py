"""A question source page we control, for the Playwright importer to read."""

import json
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates


def build_demo_router(fixtures_dir: Path, templates: Jinja2Templates) -> APIRouter:
    source = json.loads((fixtures_dir / "demo_source.json").read_text(encoding="utf-8"))
    router = APIRouter()

    @router.get("/demo/questions", response_class=HTMLResponse, include_in_schema=False)
    async def demo_questions(request: Request):
        context = {"license": source["license"], "questions": source["questions"]}
        return templates.TemplateResponse(request, "demo.html", context)

    return router
