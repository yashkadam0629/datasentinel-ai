"""Needs sqlalchemy (not used by the offline runner). Run with: pytest tests/test_document_service.py"""
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database.database import Base
from database import models  # noqa: F401
from rag.document_loader import UnsupportedDocumentError
from rag.knowledge_base import build_knowledge_base
from services.document_service import DocumentService


def _svc(tmp):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    return DocumentService(db, build_knowledge_base(embedding_model="hashing", in_memory=True), Path(tmp)), db


def test_upload_indexes_and_delete_removes_everything():
    with tempfile.TemporaryDirectory() as t:
        svc, _ = _svc(t)
        doc = svc.upload("rules.md", b"# Rules\n\nUnmatched customers must be retained with a LEFT JOIN.")
        assert doc.status == "indexed" and doc.chunk_count >= 1 and svc.kb.doc_store.count() >= 1
        assert svc.delete(doc.id) and svc.kb.doc_store.count() == 0 and not list(Path(t).iterdir())
        assert svc.delete("missing") is False


def test_failed_ingestion_is_recorded_not_raised():
    with tempfile.TemporaryDirectory() as t:
        svc, _ = _svc(t)
        doc = svc.upload("empty.txt", b"   ")
        assert doc.status == "failed" and doc.error


def test_unsupported_type_rejected_before_saving():
    with tempfile.TemporaryDirectory() as t:
        svc, _ = _svc(t)
        with pytest.raises(UnsupportedDocumentError):
            svc.upload("run.exe", b"x")
        assert svc.list() == []
