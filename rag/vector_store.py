"""Vector store abstraction with ChromaDB (production) and in-memory (tests/offline) backends."""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Optional, Protocol, Sequence

logger = logging.getLogger(__name__)


class EmbedderMismatchError(RuntimeError):
    """The collection was built with a different embedder; re-index before using it."""


@dataclass
class Hit:
    id: str
    text: str
    metadata: dict[str, Any]
    similarity: float  # cosine similarity, higher is better


class VectorStore(Protocol):
    def add(self, ids: Sequence[str], texts: Sequence[str], embeddings: Sequence[Sequence[float]],
            metadatas: Sequence[dict[str, Any]]) -> None: ...
    def query(self, embedding: Sequence[float], k: int, where: Optional[dict] = None) -> list[Hit]: ...
    def delete(self, where: dict) -> None: ...
    def count(self, where: Optional[dict] = None) -> int: ...


def clean_metadata(md: dict[str, Any]) -> dict[str, Any]:
    """Chroma accepts only str/int/float/bool values: drop None, stringify the rest."""
    return {k: (v if isinstance(v, (str, int, float, bool)) else str(v)) for k, v in md.items() if v is not None}


def _matches(md: dict[str, Any], where: Optional[dict]) -> bool:
    for key, want in (where or {}).items():
        have = md.get(key)
        if isinstance(want, (list, tuple, set)):
            if have not in want:
                return False
        elif have != want:
            return False
    return True


class InMemoryVectorStore:
    def __init__(self) -> None:
        self._rows: dict[str, tuple[str, list[float], dict[str, Any]]] = {}

    def add(self, ids, texts, embeddings, metadatas) -> None:
        for i, t, e, m in zip(ids, texts, embeddings, metadatas):
            self._rows[i] = (t, list(e), clean_metadata(m))

    def query(self, embedding, k, where=None) -> list[Hit]:
        q = list(embedding)
        qn = math.sqrt(sum(x * x for x in q)) or 1.0
        hits = []
        for i, (t, e, m) in self._rows.items():
            if not _matches(m, where):
                continue
            en = math.sqrt(sum(x * x for x in e)) or 1.0
            hits.append(Hit(i, t, m, sum(a * b for a, b in zip(q, e)) / (qn * en)))
        return sorted(hits, key=lambda h: h.similarity, reverse=True)[:k]

    def delete(self, where) -> None:
        for i in [i for i, (_, _, m) in self._rows.items() if _matches(m, where)]:
            del self._rows[i]

    def count(self, where=None) -> int:
        return sum(1 for _, _, m in self._rows.values() if _matches(m, where))


def _chroma_where(where: Optional[dict]) -> Optional[dict]:
    """Translate {'a': 1, 'b': ['x','y']} into Chroma's operator syntax."""
    if not where:
        return None
    conds = [{k: {"$in": list(v)}} if isinstance(v, (list, tuple, set)) else {k: {"$eq": v}} for k, v in where.items()]
    return conds[0] if len(conds) == 1 else {"$and": conds}


class ChromaVectorStore:
    """Persistent ChromaDB collection using cosine distance."""

    def __init__(self, persist_dir: str, collection: str, embedder_name: str) -> None:
        import chromadb  # lazy import
        self._client = chromadb.PersistentClient(path=persist_dir)
        self._col = self._client.get_or_create_collection(
            collection, metadata={"hnsw:space": "cosine", "embedder": embedder_name})
        stored = (self._col.metadata or {}).get("embedder")
        if stored and stored != embedder_name:
            raise EmbedderMismatchError(
                f"Collection '{collection}' was built with '{stored}', but '{embedder_name}' is configured. "
                "Delete the Chroma directory and re-ingest documents.")

    def add(self, ids, texts, embeddings, metadatas) -> None:
        self._col.upsert(ids=list(ids), documents=list(texts), embeddings=[list(e) for e in embeddings],
                         metadatas=[clean_metadata(m) for m in metadatas])

    def query(self, embedding, k, where=None) -> list[Hit]:
        n = self.count(where)
        if n == 0:
            return []
        res = self._col.query(query_embeddings=[list(embedding)], n_results=min(k, n),
                              where=_chroma_where(where), include=["documents", "metadatas", "distances"])
        return [Hit(i, d, m or {}, 1.0 - float(dist)) for i, d, m, dist in
                zip(res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0])]

    def delete(self, where) -> None:
        self._col.delete(where=_chroma_where(where))

    def count(self, where=None) -> int:
        if not where:
            return self._col.count()
        return len(self._col.get(where=_chroma_where(where), include=[])["ids"])
