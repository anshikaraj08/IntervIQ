"""Local embedder (D15, D22): sentence-transformers on CPU, loaded once, batched."""

import asyncio
from collections.abc import Callable

import numpy as np
from sentence_transformers import SentenceTransformer

from ..errors import GatewayError
from ..registry import EmbedderRole


class Embedder:
    def __init__(
        self,
        role: EmbedderRole,
        loader: Callable[..., SentenceTransformer] = SentenceTransformer,
    ) -> None:
        self._role = role
        self._loader = loader
        self._model: SentenceTransformer | None = None
        # One encode at a time: parallel encodes only fight over the same CPU cores.
        self._lock = asyncio.Lock()

    @property
    def loaded(self) -> bool:
        return self._model is not None

    async def load(self) -> None:
        if self._model is None:
            self._model = await asyncio.to_thread(
                self._loader, self._role.model, device="cpu", trust_remote_code=False
            )

    async def embed(self, texts: list[str]) -> np.ndarray:
        """Return one L2-normalised float32 vector per text, shape (len(texts), dim)."""
        if self._model is None:
            raise GatewayError("embedder is not loaded")
        async with self._lock:
            # CPU-bound: run in a thread so live chat turns aren't blocked.
            return await asyncio.to_thread(
                self._model.encode,
                texts,
                batch_size=self._role.batch_size,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
