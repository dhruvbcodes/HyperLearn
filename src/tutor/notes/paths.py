"""Dependency-free helpers shared by the server and the sync CLI."""

import hashlib
import re

MAX_PATH_CHARS = 512
MAX_NOTE_BYTES = 256 * 1024
HASH_RE = re.compile(r"[0-9a-f]{64}")
VAULT_RE = re.compile(r"[A-Za-z0-9 _.-]{1,64}")


def content_hash(text: str) -> str:
    """SHA-256 of the UTF-8 bytes. The CLI and the server must agree on this."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_hash(value: str) -> bool:
    return HASH_RE.fullmatch(value) is not None


def validate_note_path(path: str) -> str:
    """A relative POSIX path to a visible .md file. Raises ValueError otherwise."""
    if not path or len(path) > MAX_PATH_CHARS:
        raise ValueError("path must be 1-512 characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise ValueError("path contains control characters")
    if "\\" in path or path.startswith("/"):
        raise ValueError("path must be relative and use '/'")
    if not path.endswith(".md"):
        raise ValueError("path must end with .md")
    for segment in path.split("/"):
        if segment in ("", ".", ".."):
            raise ValueError("path has an empty or relative segment")
        if segment.startswith("."):
            raise ValueError("hidden path segments are not allowed")
    return path


def validate_vault_name(name: str) -> str:
    if VAULT_RE.fullmatch(name) is None or name != name.strip():
        raise ValueError("vault name must be 1-64 characters of letters, digits, space, _ . -")
    return name
