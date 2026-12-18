"""Split Markdown into heading-scoped chunks small enough to embed and cite."""

import re
from dataclasses import dataclass

MAX_CHARS = 1200
OVERLAP = 150

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n.*?\n(?:---|\.\.\.)[ \t]*(?:\n|\Z)", re.DOTALL)


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    heading: str
    content: str


def strip_frontmatter(text: str) -> str:
    return FRONTMATTER_RE.sub("", text, count=1)


def sections(text: str) -> list[tuple[str, str]]:
    """(breadcrumb, body) pairs. '#' lines inside code fences are not headings."""
    stack: list[tuple[int, str]] = []
    result: list[tuple[str, str]] = []
    body: list[str] = []
    in_fence = False

    def flush() -> None:
        result.append((" > ".join(title for _, title in stack), "\n".join(body).strip()))
        body.clear()

    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
        match = None if in_fence else HEADING_RE.match(line)
        if match:
            flush()
            level = len(match.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, match.group(2).strip()))
        else:
            body.append(line)
    flush()
    return result


def split_long(body: str) -> list[str]:
    """Break on paragraphs, hard-splitting oversized ones; pieces overlap by OVERLAP chars."""
    pieces: list[str] = []
    current = ""
    for paragraph in re.split(r"\n\s*\n", body):
        paragraph = paragraph.strip()
        while len(paragraph) > MAX_CHARS:  # hard split fallback
            if current:
                pieces.append(current)
                current = ""
            pieces.append(paragraph[:MAX_CHARS])
            paragraph = paragraph[MAX_CHARS - OVERLAP :]
        if not paragraph:
            continue
        if current and len(current) + len(paragraph) + 2 > MAX_CHARS:
            pieces.append(current)
            current = current[-OVERLAP:].lstrip() + "\n\n" + paragraph
            if len(current) > MAX_CHARS:
                current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        pieces.append(current)
    return pieces


def chunk_markdown(text: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    for heading, body in sections(strip_frontmatter(text)):
        if not body:
            continue
        pieces = [body] if len(body) <= MAX_CHARS else split_long(body)
        for piece in pieces:
            chunks.append(Chunk(len(chunks), heading, piece))
    return chunks
