"""Facade wiring embedder + stores + ingestor + retriever + incident memory from settings."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

from rag.embeddings import Embedder, get_embedder
from rag.incident_memory import IncidentMemory
from rag.ingestion import DocumentIngestor
from rag.retriever import KnowledgeRetriever
from rag.vector_store import ChromaVectorStore, InMemoryVectorStore, VectorStore

logger = logging.getLogger(__name__)
DOCS_COLLECTION, MEMORY_COLLECTION = "documents", "incident_memory"


@dataclass
class KnowledgeBase:
    embedder: Embedder
    doc_store: VectorStore
    memory_store: VectorStore
    ingestor: DocumentIngestor
    retriever: KnowledgeRetriever
    memory: IncidentMemory
    backend: str

    @property
    def min_relevance(self) -> float:
        return self.embedder.recommended_min_relevance

    def status(self) -> dict[str, Any]:
        """For the Settings page / health check."""
        try:
            return {"ok": True, "backend": self.backend, "embedder": self.embedder.name,
                    "document_chunks": self.doc_store.count(), "incidents": self.memory_store.count()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "backend": self.backend, "error": str(exc)}


def build_knowledge_base(persist_dir: str = "./chroma_store", embedding_model: str = "hashing",
                         in_memory: bool = False, max_chars: int = 900, overlap: int = 100) -> KnowledgeBase:
    embedder = get_embedder(embedding_model)
    if in_memory:
        doc_store, mem_store, backend = InMemoryVectorStore(), InMemoryVectorStore(), "memory"
    else:
        doc_store = ChromaVectorStore(persist_dir, DOCS_COLLECTION, embedder.name)
        mem_store = ChromaVectorStore(persist_dir, MEMORY_COLLECTION, embedder.name)
        backend = "chromadb"
    return KnowledgeBase(embedder, doc_store, mem_store, DocumentIngestor(doc_store, embedder, max_chars, overlap),
                         KnowledgeRetriever(doc_store, embedder), IncidentMemory(mem_store, embedder), backend)
