"""tutor-sync: share a chosen notes folder with your HyperLearn server.

Standard library, httpx and tutor.notes.paths only, so the CLI stays light and auditable.
Nothing leaves the machine until you confirm the preview.
"""

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from tutor.notes.paths import MAX_NOTE_BYTES, content_hash, validate_note_path

DEFAULT_API = "http://127.0.0.1:8000"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
MAX_NOTES = 5000
BATCH_BYTES = 3_500_000  # server accepts 4.5 MB bodies; leave headroom for JSON overhead
BATCH_FILES = 200
REVIEW_FILE = "Review.md"


class CliError(Exception):
    """A failure with a message that is safe to show (never contains the token)."""


@dataclass
class Scan:
    root: Path
    files: dict[str, str] = field(default_factory=dict)  # relative POSIX path -> text
    excluded: Counter[str] = field(default_factory=Counter)  # reason -> count

    @property
    def total_bytes(self) -> int:
        return sum(len(text.encode("utf-8")) for text in self.files.values())


def safe_relpath(root: Path, path: Path) -> str:
    """Relative POSIX path of a file that must resolve inside root."""
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise CliError(f"refusing path outside the folder: {path.name}")
    return resolved.relative_to(root.resolve()).as_posix()


def scan_folder(folder: Path) -> Scan:
    """Visible .md files only. Any error aborts, so a partial scan never reaches the server."""
    root = folder.resolve()
    if not root.is_dir():
        raise CliError(f"not a folder: {folder}")
    scan = Scan(root)
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(current)
        kept = []
        for name in sorted(dirnames):
            if name.startswith("."):
                scan.excluded["hidden folder"] += 1
            elif (here / name).is_symlink():
                scan.excluded["symlink"] += 1
            else:
                kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            consider_file(scan, here / name)
    if len(scan.files) > MAX_NOTES:
        raise CliError(f"{len(scan.files)} notes found; the limit is {MAX_NOTES}")
    return scan


def consider_file(scan: Scan, path: Path) -> None:
    if path.name.startswith("."):
        scan.excluded["hidden file"] += 1
    elif path.parent == scan.root and path.name == REVIEW_FILE:
        scan.excluded["generated review"] += 1  # our own output must not be synced back
    elif path.is_symlink():
        scan.excluded["symlink"] += 1
    elif path.suffix != ".md":
        scan.excluded["not markdown"] += 1
    elif path.stat().st_size > MAX_NOTE_BYTES:
        print(f"warning: skipping {path.name}: larger than 256 KB", file=sys.stderr)
        scan.excluded["too large"] += 1
    else:
        relative = safe_relpath(scan.root, path)
        try:
            validate_note_path(relative)
            scan.files[relative] = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise CliError(f"not valid UTF-8: {relative}") from None
        except ValueError:
            scan.excluded["unsupported file name"] += 1
        except OSError as exc:
            raise CliError(f"cannot read {relative}: {exc.strerror}") from None


def print_preview(scan: Scan, out: Callable[[str], None] = print) -> None:
    out(f"Would share {len(scan.files)} notes ({scan.total_bytes / 1024:.0f} KB) from {scan.root}")
    for path in sorted(scan.files)[:20]:
        out(f"  {path}")
    if len(scan.files) > 20:
        out(f"  ... and {len(scan.files) - 20} more")
    if scan.excluded:
        out("Excluded: " + ", ".join(f"{n} {why}" for why, n in sorted(scan.excluded.items())))


def check_api_url(api: str) -> str:
    parts = urlsplit(api)
    if parts.scheme == "https" and parts.hostname:
        return api.rstrip("/")
    if parts.scheme == "http" and parts.hostname in LOCAL_HOSTS:
        return api.rstrip("/")
    raise CliError("the API URL must be https (plain http is only allowed for localhost)")


def make_client(api: str, token: str) -> httpx.Client:
    return httpx.Client(
        base_url=check_api_url(api),
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
        follow_redirects=False,  # a redirect could carry the token to another host
    )


def call(client: httpx.Client, method: str, path: str, body: dict | None = None) -> httpx.Response:
    try:
        response = client.request(method, path, json=body)
    except httpx.HTTPError as exc:
        raise CliError(f"cannot reach the server ({type(exc).__name__})") from None
    if response.status_code == 401:
        raise CliError("the server rejected your token")
    if response.status_code >= 400:
        detail = ""
        try:
            raw = response.json().get("detail")
            detail = raw if isinstance(raw, str) else ""
        except (ValueError, AttributeError):
            pass
        raise CliError(f"server error {response.status_code}: {detail[:200]}".rstrip(": "))
    return response


def batches(files: dict[str, str]) -> list[list[dict[str, str]]]:
    """Group files so each request stays under BATCH_BYTES of JSON."""
    result: list[list[dict[str, str]]] = []
    current: list[dict[str, str]] = []
    size = 0
    for path, text in files.items():
        item = {"path": path, "content": text}
        item_size = len(json.dumps(item))
        if current and (size + item_size > BATCH_BYTES or len(current) >= BATCH_FILES):
            result.append(current)
            current, size = [], 0
        current.append(item)
        size += item_size
    if current:
        result.append(current)
    return result


def push(
    scan: Scan, vault: str, client: httpx.Client, out: Callable[[str], None] = print
) -> dict[str, int]:
    base = f"/vaults/{quote(vault, safe='')}/sync"
    manifest = {path: content_hash(text) for path, text in scan.files.items()}
    needed = call(client, "POST", f"{base}/plan", {"manifest": manifest}).json()["needed"]
    out(f"{len(needed)} of {len(manifest)} notes need uploading")
    for batch in batches({path: scan.files[path] for path in needed}):
        call(client, "POST", f"{base}/files", {"files": batch})
    counts = call(client, "POST", f"{base}/commit", {"manifest": manifest}).json()
    out("Synced: " + ", ".join(f"{n} {name}" for name, n in counts.items()))
    return counts


def write_review(folder: Path, client: httpx.Client) -> Path:
    target = folder / REVIEW_FILE
    if target.is_symlink():
        raise CliError(f"refusing to overwrite a symlink: {REVIEW_FILE}")
    if not folder.is_dir():
        raise CliError(f"not a folder: {folder}")
    text = call(client, "GET", "/reviews/export.md").text
    fd, temp = tempfile.mkstemp(dir=folder, prefix=".review-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, target)  # atomic: readers see the old file or the new one
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return target


def token_from_env() -> str:
    token = os.environ.get("HYPERLEARN_TOKEN")
    if not token:
        raise CliError("set HYPERLEARN_TOKEN (create one in the web app)")
    return token


def run(args: argparse.Namespace) -> None:
    if args.command == "preview":
        print_preview(scan_folder(args.folder))
        return
    api = args.api or os.environ.get("HYPERLEARN_API", DEFAULT_API)
    if args.command == "review":
        with make_client(api, token_from_env()) as client:
            print(f"Wrote {write_review(args.folder, client)}")
        return
    scan = scan_folder(args.folder)  # any scan error stops here, before the server is contacted
    print_preview(scan)
    if not scan.files:
        raise CliError("nothing to share")
    if not args.yes and input("Upload these notes? [y/N] ").strip().lower() != "y":
        raise CliError("cancelled")
    with make_client(api, token_from_env()) as client:
        push(scan, args.vault, client)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tutor-sync", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preview", help="list what would be shared").add_argument(
        "folder", type=Path
    )
    push_cmd = commands.add_parser("push", help="sync a folder to a vault")
    push_cmd.add_argument("folder", type=Path)
    push_cmd.add_argument("--vault", required=True, help="vault name on the server")
    push_cmd.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    review_cmd = commands.add_parser("review", help="write Review.md into the folder")
    review_cmd.add_argument("folder", type=Path)
    for cmd in (push_cmd, review_cmd):
        cmd.add_argument("--api", help=f"server URL (env HYPERLEARN_API, default {DEFAULT_API})")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except CliError as exc:
        sys.exit(f"error: {exc}")
    except (EOFError, KeyboardInterrupt):
        sys.exit("cancelled")
