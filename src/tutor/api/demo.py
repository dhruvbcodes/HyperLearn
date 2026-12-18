"""A question source page we control, for the Playwright importer to read."""

import hmac
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import SecretStr

DEMO_KEY_HEADER = "x-demo-key"


def key_matches(request: Request, demo_key: SecretStr | None) -> bool:
    if demo_key is None:
        return False
    supplied = request.headers.get(DEMO_KEY_HEADER, "")
    return hmac.compare_digest(supplied.encode(), demo_key.get_secret_value().encode())


def build_demo_router(
    fixtures_dir: Path, templates: Jinja2Templates, demo_key: SecretStr | None
) -> APIRouter:
    source = json.loads((fixtures_dir / "demo_source.json").read_text(encoding="utf-8"))
    router = APIRouter()

    @router.get("/demo/questions", response_class=HTMLResponse, include_in_schema=False)
    async def demo_questions(request: Request):
        # The page carries reference SQL, so it is hidden unless the caller holds the key.
        if not key_matches(request, demo_key):
            raise HTTPException(404)
        context = {"license": source["license"], "questions": source["questions"]}
        return templates.TemplateResponse(request, "demo.html", context)

    return router
