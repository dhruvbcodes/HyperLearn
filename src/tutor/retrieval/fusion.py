"""Reciprocal rank fusion: merges rankings without comparing their incompatible scores."""

from collections import defaultdict


def rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    """Rankings list ids best first. Returns (id, score) best first; ties keep first-seen order."""
    scores: dict[int, float] = defaultdict(float)
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] += 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])
