"""Document upload/index/delete, keeping the SQL `documents` table and vector store in sync."""
from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from database.models import Document
from rag.document_loader import MAX_BYTES, DocumentLoadError, detect_type, safe_filename
from rag.knowledge_base import KnowledgeBase

logger = logging.getLogger(__name__)


class DocumentService:
    def __init__(self, db: Session, kb: KnowledgeBase, upload_dir: Path) -> None:
        self.db, self.kb, self.upload_dir = db, kb, Path(upload_dir)

    def upload(self, filename: str, content: bytes, category: Optional[str] = None) -> Document:
        """Validate, store, index. Always returns the Document row (status indexed or failed)."""
        filename = safe_filename(filename)
        doc_type = detect_type(filename)  # raises UnsupportedDocumentError
        if len(content) > MAX_BYTES:
            raise DocumentLoadError(f"File exceeds {MAX_BYTES // (1024 * 1024)} MB limit")
        doc = Document(id=str(uuid.uuid4()), filename=filename, doc_type=doc_type, category=category or "documentation",
                       status="pending")
        self.db.add(doc)
        self.db.commit()
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        path = self.upload_dir / f"{doc.id}_{filename}"
        path.write_bytes(content)
        try:
            res = self.kb.ingestor.ingest(path, document_id=doc.id, filename=filename, category=category)
            doc.status, doc.chunk_count, doc.category = "indexed", res.chunk_count, res.category
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI as ingestion status
            logger.warning("Ingestion failed for %s: %s", filename, exc)
            doc.status, doc.error = "failed", str(exc)
        self.db.commit()
        return doc

    def delete(self, document_id: str) -> bool:
        doc = self.db.get(Document, document_id)
        if not doc:
            return False
        self.kb.ingestor.delete(document_id)
        for f in self.upload_dir.glob(f"{document_id}_*"):
            f.unlink(missing_ok=True)
        self.db.delete(doc)
        self.db.commit()
        return True

    def list(self) -> list[Document]:
        return self.db.query(Document).order_by(Document.uploaded_at.desc()).all()
