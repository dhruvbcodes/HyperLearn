"""Readable names for topic and skill slugs: the one place the UI takes them from."""

TOPIC_LABELS = {
    "sql-window-functions": "SQL window functions",
    "rag-system-design": "RAG system design",
    "my-notes": "From your notes",
}

SKILL_LABELS = {
    "ties": "Ties and ranking",
    "partitions": "Partitions",
    "gaps": "Gaps and streaks",
    "frames": "Window frames",
    "offsets": "Previous and next rows",
    "rag-chunking": "Chunking",
    "rag-retrieval": "Retrieval",
    "rag-grounding": "Grounded answers",
    "rag-evaluation": "Evaluation",
}


def fallback(slug: str) -> str:
    """Imported questions can bring slugs nobody has named yet."""
    words = slug.replace("-", " ")
    return words[:1].upper() + words[1:]


def topic_label(slug: str) -> str:
    return TOPIC_LABELS.get(slug) or fallback(slug)


def skill_label(slug: str) -> str:
    return SKILL_LABELS.get(slug) or fallback(slug)
