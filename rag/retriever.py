"""Semantic retrieval with metadata filtering, light lexical re-ranking and 0-1 relevance scores.

Implements the `Retriever` protocol used by RAGDocumentationAgent.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

from rag.embeddings import Embedder
from rag.vector_store import VectorStore

logger = logging.getLogger(__name__)
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "with", "by"}
VECTOR_WEIGHT = 0.85  # relevance = 0.85 * cosine similarity + 0.15 * query-term overlap


def _terms(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9_]+", text.lower()) if t not in _STOP and len(t) > 2}


class KnowledgeRetriever:
    def __init__(self, store: VectorStore, embedder: Embedder, oversample: int = 3) -> None:
        self.store, self.embedder, self.oversample = store, embedder, oversample

    def retrieve(self, query: str, k: int = 5, filters: Optional[dict] = None) -> list[dict[str, Any]]:
        """Return up to k dicts: text, source, section, page, score (0-1), category, doc_type, document_id."""
        if not query.strip():
            return []
        hits = self.store.query(self.embedder.embed([query])[0], k=k * self.oversample, where=filters)
        q_terms = _terms(query)
        out, seen = [], set()
        for h in hits:
            key = re.sub(r"\s+", " ", h.text.lower())[:160]
            if key in seen:  # near-duplicate chunks from overlapping documents
                continue
            seen.add(key)
            overlap = len(q_terms & _terms(h.text)) / len(q_terms) if q_terms else 0.0
            score = max(0.0, min(1.0, VECTOR_WEIGHT * h.similarity + (1 - VECTOR_WEIGHT) * overlap))
            md = h.metadata
            out.append({"text": h.text, "source": md.get("source", "unknown"), "section": md.get("section"),
                        "page": md.get("page"), "score": round(score, 4), "category": md.get("category"),
                        "doc_type": md.get("doc_type"), "document_id": md.get("document_id")})
        out.sort(key=lambda r: r["score"], reverse=True)
        logger.debug("retrieve(%r) -> %d results", query[:60], len(out[:k]))
        return out[:k]
