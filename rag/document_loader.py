"""Safe document loading. Extension allow-list, size limit, filename sanitising."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SUPPORTED = {".md": "md", ".markdown": "md", ".txt": "txt", ".sql": "sql", ".py": "py", ".csv": "csv", ".pdf": "pdf"}
MAX_BYTES = 10 * 1024 * 1024
MAX_CSV_ROWS = 5000


class DocumentLoadError(Exception):
    pass


class UnsupportedDocumentError(DocumentLoadError):
    pass


@dataclass
class Segment:
    text: str
    page: Optional[int] = None


def safe_filename(name: str) -> str:
    """Strip any path components and unsafe characters (prevents path traversal)."""
    base = Path(name.replace("\\", "/")).name
    base = re.sub(r"[^A-Za-z0-9._\- ]", "_", base).strip(" .")
    if not base:
        raise DocumentLoadError("Invalid filename")
    return base


def detect_type(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED:
        raise UnsupportedDocumentError(f"Unsupported file type '{ext}'. Allowed: {sorted(set(SUPPORTED))}")
    return SUPPORTED[ext]


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _render_csv(path: Path) -> str:
    """Render schema-doc CSV rows as 'header: value | header: value' lines."""
    rows = list(csv.reader(io.StringIO(_read_text(path))))
    if len(rows) < 2:
        raise DocumentLoadError("CSV has no data rows")
    header, lines = [h.strip() for h in rows[0]], []
    for r in rows[1: MAX_CSV_ROWS + 1]:
        lines.append(" | ".join(f"{h}: {v.strip()}" for h, v in zip(header, r) if v.strip()))
    return "\n".join(lines)


def _read_pdf(path: Path) -> list[Segment]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentLoadError("PDF support requires the 'pypdf' package") from exc
    try:
        reader = PdfReader(str(path))
        segs = [Segment((p.extract_text() or "").strip(), i) for i, p in enumerate(reader.pages, 1)]
    except Exception as exc:  # noqa: BLE001
        raise DocumentLoadError(f"Could not read PDF: {exc}") from exc
    segs = [s for s in segs if s.text]
    if not segs:
        raise DocumentLoadError("PDF contains no extractable text (it may be a scanned image)")
    return segs


def load_document(path: str | Path, doc_type: Optional[str] = None) -> list[Segment]:
    """Return text segments (one per PDF page, otherwise one segment)."""
    p = Path(path)
    if not p.is_file():
        raise DocumentLoadError(f"File not found: {p.name}")
    if p.stat().st_size > MAX_BYTES:
        raise DocumentLoadError(f"File exceeds {MAX_BYTES // (1024 * 1024)} MB limit")
    doc_type = doc_type or detect_type(p.name)
    if doc_type == "pdf":
        return _read_pdf(p)
    text = _render_csv(p) if doc_type == "csv" else _read_text(p)
    if not text.strip():
        raise DocumentLoadError("Document is empty")
    return [Segment(text)]
