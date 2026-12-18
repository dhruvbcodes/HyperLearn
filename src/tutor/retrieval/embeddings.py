"""Static-embedding model (Model2Vec): CPU-only, tiny, no GPU or API key needed."""

import asyncio
import os
from typing import Any, Protocol

import numpy as np

DIM = 256
MODEL_NAME = "minishlab/potion-base-8M"
MODEL_REVISION = "bf8b056651a2c21b8d2565580b8569da283cab23"  # pinned: no silent model swaps
SERVERLESS_CACHE = "/tmp/hl-models"  # noqa: S108 (the only writable path on Vercel)


class Embedder(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


def normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.where(norms == 0, 1, norms)


class Model2VecEmbedder:
    def __init__(self) -> None:
        self._model: Any = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _load() -> Any:
        # Heavy imports stay out of module load. HF_HOME must be set before huggingface_hub loads.
        if os.environ.get("VERCEL"):
            os.environ.setdefault("HF_HOME", SERVERLESS_CACHE)
        from huggingface_hub import snapshot_download
        from model2vec import StaticModel

        # model2vec's loader cannot pin a revision, so resolve the pinned snapshot ourselves.
        local = snapshot_download(  # noqa: S615
            MODEL_NAME,
            revision=MODEL_REVISION,
            allow_patterns=["config.json", "model.safetensors", "tokenizer.json"],
        )
        return StaticModel.from_pretrained(local, force_download=False)

    async def _get_model(self) -> Any:
        async with self._lock:
            if self._model is None:
                self._model = await asyncio.to_thread(self._load)
            return self._model

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = await self._get_model()
        vectors = await asyncio.to_thread(model.encode, texts)
        return normalize(np.asarray(vectors, dtype=np.float32)).tolist()
