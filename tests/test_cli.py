import json
import os
from pathlib import Path

import httpx
import pytest

from tutor import vault_cli
from tutor.config import PROJECT_ROOT
from tutor.notes.paths import content_hash

SAMPLE = PROJECT_ROOT / "fixtures" / "sample_vault"


def write(path: Path, text: str = "# T\nbody\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_scan_sample_vault_excludes_hidden_and_attachments():
    scan = vault_cli.scan_folder(SAMPLE)
    assert sorted(scan.files) == [
        "frames-running-totals.md",
        "lag-lead.md",
        "partition-by.md",
        "rag-basics.md",
        "ranking-and-ties.md",
        "study-plan.md",
    ]
    assert scan.excluded["hidden folder"] == 1 and scan.excluded["not markdown"] == 1


def test_scan_skips_hidden_symlinks_oversized_and_generated(tmp_path, capsys):
    vault = tmp_path / "vault"
    write(vault / "keep.md")
    write(vault / "sub" / "deep.md")
    write(vault / ".hidden.md")
    write(vault / ".git" / "x.md")
    write(vault / "Review.md")
    write(vault / "big.md", "x" * (256 * 1024 + 1))
    write(vault / "notes.txt")
    secret = write(tmp_path / "outside.md", "secret")
    (vault / "link.md").symlink_to(secret)
    (vault / "linkdir").symlink_to(tmp_path, target_is_directory=True)

    scan = vault_cli.scan_folder(vault)
    assert sorted(scan.files) == ["keep.md", "sub/deep.md"]
    assert scan.excluded["symlink"] == 2
    assert scan.excluded["too large"] == 1 and scan.excluded["generated review"] == 1
    assert "big.md" in capsys.readouterr().err


def test_path_escape_is_refused(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    outside = write(tmp_path / "outside.md")
    with pytest.raises(vault_cli.CliError):
        vault_cli.safe_relpath(root, outside)
    (root / "evil.md").symlink_to(outside)
    with pytest.raises(vault_cli.CliError):
        vault_cli.safe_relpath(root, root / "evil.md")


def test_invalid_utf8_aborts_scan(tmp_path):
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(vault_cli.CliError, match="UTF-8"):
        vault_cli.scan_folder(tmp_path)


def test_too_many_notes(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_cli, "MAX_NOTES", 1)
    write(tmp_path / "a.md")
    write(tmp_path / "b.md")
    with pytest.raises(vault_cli.CliError, match="limit"):
        vault_cli.scan_folder(tmp_path)


@pytest.mark.parametrize(
    "url", ["http://example.com", "http://127.0.0.1.evil.com", "ftp://localhost", "localhost:8000"]
)
def test_remote_http_refused(url):
    with pytest.raises(vault_cli.CliError):
        vault_cli.check_api_url(url)


@pytest.mark.parametrize(
    "url", ["http://localhost:8000", "http://127.0.0.1:8765/", "http://[::1]:8000", "https://x.app"]
)
def test_allowed_api_urls(url):
    assert vault_cli.check_api_url(url) == url.rstrip("/")


class FakeServer:
    """Just enough of the sync API to check the CLI's protocol."""

    def __init__(self, have: set[str] = frozenset()):
        self.have = set(have)
        self.requests: list[tuple[str, str]] = []
        self.uploaded: dict[str, str] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer hl_tok"
        self.requests.append((request.method, request.url.path))
        body = json.loads(request.content) if request.content else {}
        if request.url.path.endswith("/plan"):
            needed = [p for p, h in body["manifest"].items() if h not in self.have]
            return httpx.Response(200, json={"needed": needed})
        if request.url.path.endswith("/files"):
            for item in body["files"]:
                self.uploaded[item["path"]] = item["content"]
            return httpx.Response(200, json={"stored": []})
        if request.url.path.endswith("/commit"):
            return httpx.Response(200, json={"added": len(body["manifest"]), "updated": 0})
        if request.url.path == "/reviews/export.md":
            return httpx.Response(200, text="# HyperLearn review\n")
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(
            base_url="http://127.0.0.1:8000",
            transport=httpx.MockTransport(self.handler),
            headers={"Authorization": "Bearer hl_tok"},
        )


def test_push_uploads_only_needed_files():
    scan = vault_cli.scan_folder(SAMPLE)
    known = content_hash(scan.files["lag-lead.md"])
    server = FakeServer(have={known})
    lines: list[str] = []
    vault_cli.push(scan, "my vault", server.client(), out=lines.append)
    assert "lag-lead.md" not in server.uploaded and len(server.uploaded) == 5
    assert [path for _, path in server.requests][0] == "/vaults/my vault/sync/plan"
    assert server.requests[-1][1].endswith("/commit")
    assert lines[0].startswith("5 of 6")


def test_batches_respect_size_limits(monkeypatch):
    monkeypatch.setattr(vault_cli, "BATCH_BYTES", 200)
    files = {f"n{i}.md": "x" * 100 for i in range(5)}
    groups = vault_cli.batches(files)
    assert len(groups) == 5 and [i["path"] for g in groups for i in g] == list(files)
    monkeypatch.setattr(vault_cli, "BATCH_BYTES", 10**9)
    monkeypatch.setattr(vault_cli, "BATCH_FILES", 2)
    assert [len(g) for g in vault_cli.batches(files)] == [2, 2, 1]


def test_server_errors_become_cli_errors():
    client = httpx.Client(
        base_url="http://127.0.0.1:1",
        transport=httpx.MockTransport(lambda r: httpx.Response(409, json={"detail": "try again"})),
    )
    with pytest.raises(vault_cli.CliError, match="409.*try again"):
        vault_cli.call(client, "POST", "/x", {})
    unauth = httpx.Client(
        base_url="http://127.0.0.1:1", transport=httpx.MockTransport(lambda r: httpx.Response(401))
    )
    with pytest.raises(vault_cli.CliError, match="token"):
        vault_cli.call(unauth, "GET", "/x")


def test_review_written_atomically(tmp_path):
    target = write(tmp_path / "Review.md", "old")
    vault_cli.write_review(tmp_path, FakeServer().client())
    assert target.read_text() == "# HyperLearn review\n"
    assert [p.name for p in tmp_path.iterdir()] == ["Review.md"]


def test_review_refuses_symlink(tmp_path):
    victim = write(tmp_path / "victim.txt", "keep")
    folder = tmp_path / "v"
    folder.mkdir()
    (folder / "Review.md").symlink_to(victim)
    with pytest.raises(vault_cli.CliError, match="symlink"):
        vault_cli.write_review(folder, FakeServer().client())
    assert victim.read_text() == "keep"


def test_scan_error_means_server_is_never_contacted(tmp_path, monkeypatch):
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe")
    monkeypatch.setenv("HYPERLEARN_TOKEN", "hl_tok")
    monkeypatch.setattr(vault_cli, "make_client", lambda *a: pytest.fail("contacted the server"))
    with pytest.raises(SystemExit) as exit_info:
        vault_cli.main(["push", str(tmp_path), "--vault", "v", "--yes"])
    assert "UTF-8" in str(exit_info.value)


def test_push_asks_for_confirmation(tmp_path, monkeypatch):
    write(tmp_path / "a.md")
    monkeypatch.setenv("HYPERLEARN_TOKEN", "hl_tok")
    monkeypatch.setattr("builtins.input", lambda _: "n")
    monkeypatch.setattr(vault_cli, "make_client", lambda *a: pytest.fail("contacted the server"))
    with pytest.raises(SystemExit, match="cancelled"):
        vault_cli.main(["push", str(tmp_path), "--vault", "v"])


def test_token_is_required_and_never_printed(tmp_path, monkeypatch, capsys):
    write(tmp_path / "a.md")
    monkeypatch.delenv("HYPERLEARN_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="HYPERLEARN_TOKEN"):
        vault_cli.main(["push", str(tmp_path), "--vault", "v", "--yes"])
    assert os.environ.get("HYPERLEARN_TOKEN") is None
    vault_cli.main(["preview", str(tmp_path)])
    assert "Would share 1 notes" in capsys.readouterr().out
