"""Document ingestion: load -> chunk -> embed -> store, with metadata for citations/filtering."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from rag.document_loader import detect_type, load_document, safe_filename
from rag.embeddings import Embedder
from rag.text_splitter import split_document
from rag.vector_store import VectorStore

logger = logging.getLogger(__name__)


@dataclass
class IngestResult:
    document_id: str
    filename: str
    doc_type: str
    category: str
    chunk_count: int


def infer_category(filename: str, doc_type: str) -> str:
    n = filename.lower()
    if "business" in n and "rule" in n:
        return "business_rules"
    if "troubleshoot" in n:
        return "troubleshooting"
    if "incident" in n:
        return "incident_report"
    return {"sql": "sql", "py": "python", "csv": "schema"}.get(doc_type, "documentation")


class DocumentIngestor:
    def __init__(self, store: VectorStore, embedder: Embedder, max_chars: int = 900, overlap: int = 100) -> None:
        self.store, self.embedder, self.max_chars, self.overlap = store, embedder, max_chars, overlap

    def ingest(self, path: str | Path, *, document_id: str, filename: Optional[str] = None,
               category: Optional[str] = None, pipeline: Optional[str] = None) -> IngestResult:
        """Index a file. Re-ingesting the same document_id replaces its previous chunks."""
        filename = safe_filename(filename or Path(path).name)
        doc_type = detect_type(filename)
        segments = load_document(path, doc_type)
        chunks = split_document([(s.text, s.page) for s in segments], doc_type, self.max_chars, self.overlap)
        if not chunks:
            raise ValueError("No indexable content found in document")
        category = category or infer_category(filename, doc_type)

        # Embed with context (file + section) so section titles influence retrieval.
        texts = [f"{filename} | {c.section or ''}\n{c.text}" for c in chunks]
        embeddings = self.embedder.embed(texts)
        self.store.delete({"document_id": document_id})
        self.store.add(
            ids=[f"{document_id}:{c.index}" for c in chunks],
            texts=[c.text for c in chunks], embeddings=embeddings,
            metadatas=[{"document_id": document_id, "source": filename, "doc_type": doc_type, "category": category,
                        "section": c.section, "page": c.page, "chunk_index": c.index, "pipeline": pipeline}
                       for c in chunks])
        logger.info("Indexed %s: %d chunks (%s, %s)", filename, len(chunks), doc_type, category)
        return IngestResult(document_id, filename, doc_type, category, len(chunks))

    def delete(self, document_id: str) -> None:
        self.store.delete({"document_id": document_id})
