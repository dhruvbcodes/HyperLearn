"""Scrapes the demo page in a real Chromium. Run with RUN_PLAYWRIGHT=1 after
`uv run --group importer playwright install chromium`."""

import json
import os
import socket
import threading
import time

import pytest
import uvicorn

from tutor.api.app import create_app
from tutor.config import PROJECT_ROOT, Settings
from tutor.questions.sources.playwright_demo import scrape

pytestmark = pytest.mark.skipif(os.environ.get("RUN_PLAYWRIGHT") != "1", reason="RUN_PLAYWRIGHT=1")

DEMO_KEY = "demo-key"
DEMO = json.loads((PROJECT_ROOT / "fixtures" / "demo_source.json").read_text(encoding="utf-8"))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def base_url():
    settings = Settings(
        _env_file=None,
        allowed_hosts=["127.0.0.1"],
        secret_key="s",  # noqa: S106
        demo_key=DEMO_KEY,
    )
    port = free_port()
    config = uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


async def test_scrape_reads_every_card(base_url):
    url = f"{base_url}/demo/questions#ignored"
    items = await scrape(url, demo_key=DEMO_KEY)
    assert len(items) == 4
    by_id = {item.provider_id: item for item in items}
    for raw in DEMO["questions"]:
        item = by_id[raw["provider_id"]]
        assert item.topic == raw["topic"] and item.skill == raw["skill"]
        assert item.difficulty == raw["difficulty"] and item.ordered is raw["ordered"]
        assert item.datasets == tuple(raw["datasets"])
        assert item.prompt == raw["prompt"]
        assert item.reference_sql == raw["reference_sql"]
        assert item.hints == tuple(raw["hints"])
        assert item.license == DEMO["license"]
        assert item.source_url == f"{base_url}/demo/questions"


async def test_scrape_without_the_key_finds_no_page(base_url):
    with pytest.raises(Exception, match="CARD|article.question|Timeout"):
        await scrape(f"{base_url}/demo/questions")
