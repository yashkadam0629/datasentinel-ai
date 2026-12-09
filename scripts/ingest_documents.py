"""Index the sample documentation (or any folder) into ChromaDB and the documents table.

Usage: python -m scripts.ingest_documents [folder]
"""
import sys
from pathlib import Path

from backend.config import BASE_DIR, get_settings
from backend.logging_config import setup_logging
from database.database import SessionLocal, init_db
from rag.document_loader import SUPPORTED
from rag.knowledge_base import build_knowledge_base
from services.document_service import DocumentService

if __name__ == "__main__":
    setup_logging()
    s = get_settings()
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else BASE_DIR / "documents" / "sample_documentation"
    init_db()
    kb = build_knowledge_base(s.chroma_persist_dir, s.embedding_model, False, s.rag_chunk_chars, s.rag_chunk_overlap)
    with SessionLocal() as db:
        svc = DocumentService(db, kb, Path(s.documents_dir))
        existing = {d.filename for d in svc.list()}
        for f in sorted(folder.iterdir()):
            if f.suffix.lower() in SUPPORTED and f.name not in existing:
                d = svc.upload(f.name, f.read_bytes())
                print(f"{d.filename}: {d.status} ({d.chunk_count} chunks){' - ' + d.error if d.error else ''}")
    print("Knowledge base:", kb.status())
