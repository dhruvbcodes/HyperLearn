"""Pure metric functions for the evaluation harness."""

import math
from collections import Counter
from collections.abc import Hashable, Sequence


def dedupe(ranked: Sequence[str]) -> list[str]:
    """Documents in first-seen order: several chunks of one note count once."""
    return list(dict.fromkeys(ranked))


def recall_at_k(ranked: Sequence[str], relevant: set[str], k: int) -> float:
    """Share of the relevant documents found in the first k distinct results."""
    if not relevant:
        raise ValueError("a query needs at least one relevant document")
    return len(set(dedupe(ranked)[:k]) & relevant) / len(relevant)


def reciprocal_rank(ranked: Sequence[str], relevant: set[str]) -> float:
    """1 / rank of the first relevant document, or 0 when none was returned."""
    for rank, path in enumerate(dedupe(ranked), start=1):
        if path in relevant:
            return 1 / rank
    return 0.0


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def cohen_kappa(a: Sequence[Hashable], b: Sequence[Hashable]) -> float:
    """Agreement between two raters beyond chance: 1 perfect, 0 chance level."""
    if len(a) != len(b) or not a:
        raise ValueError("need two equally long, non-empty label lists")
    total = len(a)
    observed = sum(x == y for x, y in zip(a, b, strict=True)) / total
    counts_a, counts_b = Counter(a), Counter(b)
    chance = sum(counts_a[label] * counts_b[label] for label in counts_a) / total**2
    if math.isclose(chance, 1.0):
        return 1.0 if math.isclose(observed, 1.0) else 0.0  # both raters used one label only
    return (observed - chance) / (1 - chance)


def percentile(values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile (pct in 0..100)."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]
