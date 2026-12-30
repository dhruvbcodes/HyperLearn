import hashlib
import re
import subprocess
import tomllib

import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.config import PROJECT_ROOT, Settings

STATIC = PROJECT_ROOT / "src" / "tutor" / "ui" / "static"
VENDOR = STATIC / "vendor" / "tinyasr"
README = (VENDOR / "README.md").read_text()
WASM = ["tinyasr.wasm", "tinyasr-relaxed.wasm"]
SERVED = [
    "voice.js",
    "voice.css",
    "voice-worker.js",
    "voice-capture.js",
    *(f"vendor/tinyasr/{name}" for name in [*WASM, "LICENSE", "README.md"]),
]


@pytest.fixture
def client():
    settings = Settings(_env_file=None, allowed_hosts=["testserver"], secret_key="test-secret")  # noqa: S106
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.mark.parametrize("name", [*WASM, "LICENSE"])
def test_vendored_file_matches_recorded_hash(name):
    recorded = re.search(rf"^\| `{re.escape(name)}` \|.*`([0-9a-f]{{64}})` \|$", README, re.M)
    assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == recorded[1]


def test_worker_pins_the_recorded_model():
    worker = (STATIC / "voice-worker.js").read_text()
    rows = re.findall(r"^\| `models/(\S+)` \| (\d+) \| `([0-9a-f]{64})` \|$", README, re.M)
    assert len(rows) == 2
    for name, size, digest in rows:
        assert f"}}{name}`" in worker
        assert f"size: {size}," in worker
        assert f'sha256: "{digest}"' in worker
    assert re.search(r"/resolve/[0-9a-f]{40}/models/", worker)


@pytest.mark.parametrize("path", ["/", "/static/voice-worker.js"])
def test_policies_allow_only_what_voice_needs(client, path):
    headers = client.get(path).headers
    assert headers["content-security-policy"] == (
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
        "connect-src 'self' https://huggingface.co https://*.hf.co; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    assert headers["permissions-policy"] == "microphone=(self), camera=(), geolocation=()"


@pytest.mark.parametrize("name", WASM)
def test_wasm_is_served_with_its_media_type(client, name):
    response = client.get(f"/static/vendor/tinyasr/{name}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/wasm"


def test_page_loads_voice_input(client):
    page = client.get("/").text
    assert '<script src="/static/voice.js" defer></script>' in page
    assert '<link rel="stylesheet" href="/static/voice.css">' in page


def test_voice_files_are_packaged_and_deployed():
    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text())
    assert "src/tutor" in pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    files = [f"src/tutor/ui/static/{name}" for name in SERVED]
    assert all((PROJECT_ROOT / name).is_file() for name in files)
    # Both the wheel build and the Vercel upload skip ignored files.
    for ignore_file in (".gitignore", ".vercelignore"):
        ignored = subprocess.run(  # noqa: S603
            ["git", "-c", f"core.excludesFile={PROJECT_ROOT / ignore_file}"]  # noqa: S607
            + ["check-ignore", "--no-index", *files],
            cwd=PROJECT_ROOT,
            capture_output=True,
        )
        assert ignored.returncode == 1, ignored.stdout
