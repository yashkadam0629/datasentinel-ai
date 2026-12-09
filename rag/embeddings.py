"""Embedding providers. Vectors from different embedders are NOT compatible, so the vector
store records the embedder name and refuses to mix them."""
from __future__ import annotations

import hashlib
import logging
import math
import re
from typing import Protocol

logger = logging.getLogger(__name__)
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "be", "by", "with", "as", "at", "it", "this", "that"}


class Embedder(Protocol):
    name: str
    recommended_min_relevance: float

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """Dependency-free LEXICAL embedder (hashed unigrams + bigrams, L2-normalised).

    Not semantic: it matches shared words, not meaning. Use for tests/offline demos; use
    SentenceTransformerEmbedder for real semantic retrieval."""

    recommended_min_relevance = 0.08

    def __init__(self, dim: int = 512) -> None:
        self.dim, self.name = dim, f"hashing-{dim}"

    def _vec(self, text: str) -> list[float]:
        toks = [t for t in re.findall(r"[a-z0-9_]+", text.lower()) if t not in _STOP]
        feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
        v = [0.0] * self.dim
        counts: dict[str, int] = {}
        for f in feats:
            counts[f] = counts.get(f, 0) + 1
        for f, c in counts.items():
            h = int(hashlib.md5(f.encode()).hexdigest(), 16)
            v[h % self.dim] += (1.0 if (h >> 64) & 1 else -1.0) * (1.0 + math.log(c))
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class SentenceTransformerEmbedder:
    recommended_min_relevance = 0.25

    def __init__(self, model_name: str) -> None:
        from sentence_transformers import SentenceTransformer  # lazy: heavy import
        self._model = SentenceTransformer(model_name)
        self.name = model_name

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._model.encode(texts, normalize_embeddings=True, show_progress_bar=False).tolist()


def get_embedder(model_name: str) -> Embedder:
    """'hashing' selects the offline embedder; anything else is a sentence-transformers model.
    If sentence-transformers is unavailable we fail loudly rather than silently degrade."""
    if model_name.lower().startswith("hashing"):
        return HashingEmbedder()
    try:
        return SentenceTransformerEmbedder(model_name)
    except ImportError as exc:
        raise RuntimeError("sentence-transformers is not installed. Install it, or set "
                           "EMBEDDING_MODEL=hashing for the offline lexical embedder.") from exc
