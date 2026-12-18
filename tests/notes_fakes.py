import re
import zlib

from tutor.llm.explain import ExplanationOut
from tutor.retrieval.embeddings import DIM


class HashEmbedder:
    """Deterministic bag-of-words embedding: no model download, shared words are similar."""

    def __init__(self) -> None:
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        vectors = []
        for text in texts:
            vector = [0.0] * DIM
            for word in re.findall(r"\w+", text.lower()):
                vector[zlib.crc32(word.encode()) % DIM] += 1.0
            norm = sum(x * x for x in vector) ** 0.5 or 1.0
            vectors.append([x / norm for x in vector])
        return vectors


class FakeLLM:
    def __init__(self, out: ExplanationOut | Exception) -> None:
        self.out = out
        self.prompts: list[tuple[str, str]] = []

    async def structured(self, system: str, user: str, schema: type = ExplanationOut):
        self.prompts.append((system, user))
        if isinstance(self.out, Exception):
            raise self.out
        return self.out
