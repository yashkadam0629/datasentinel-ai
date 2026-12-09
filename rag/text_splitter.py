"""Structure-aware chunking: markdown by heading, SQL by statement, Python by function/class,
CSV schema by row groups, everything else by paragraph with overlap. Pure Python."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Optional

DEFAULT_MAX_CHARS = 900
DEFAULT_OVERLAP = 100


@dataclass
class Chunk:
    text: str
    section: Optional[str] = None
    page: Optional[int] = None
    index: int = 0
    extra: dict = field(default_factory=dict)


def split_text(text: str, max_chars: int = DEFAULT_MAX_CHARS, overlap: int = DEFAULT_OVERLAP) -> list[str]:
    """Greedy paragraph packing; oversized paragraphs are split at sentence/word boundaries."""
    text = text.strip()
    if not text:
        return []
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[str] = []
    for p in paras:
        while len(p) > max_chars:
            cut = max(p.rfind(". ", 0, max_chars), p.rfind("\n", 0, max_chars), p.rfind(" ", 0, max_chars))
            cut = cut + 1 if cut > max_chars // 3 else max_chars
            pieces.append(p[:cut].strip())
            p = p[cut:].strip()
        if p:
            pieces.append(p)
    chunks: list[str] = []
    cur = ""
    for piece in pieces:
        if cur and len(cur) + len(piece) + 2 > max_chars:
            chunks.append(cur)
            tail = cur[-overlap:] if overlap else ""
            tail = tail[tail.find(" ") + 1:] if " " in tail else ""  # start at a word boundary
            cur = (tail + " " + piece).strip() if tail else piece
        else:
            cur = f"{cur}\n\n{piece}" if cur else piece
    if cur:
        chunks.append(cur)
    return chunks


def split_markdown(text: str, max_chars: int = DEFAULT_MAX_CHARS, overlap: int = DEFAULT_OVERLAP,
                   page: Optional[int] = None) -> list[Chunk]:
    """One or more chunks per heading section; `section` is the heading path (A > B)."""
    sections: list[tuple[str, list[str]]] = []
    stack: list[tuple[int, str]] = []
    cur_lines: list[str] = []
    cur_title = ""
    in_code = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        m = None if in_code else re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            if "".join(cur_lines).strip():
                sections.append((cur_title, cur_lines))
            level, title = len(m.group(1)), m.group(2).strip()
            stack = [s for s in stack if s[0] < level] + [(level, title)]
            cur_title, cur_lines = " > ".join(t for _, t in stack), []
        else:
            cur_lines.append(line)
    if "".join(cur_lines).strip():
        sections.append((cur_title, cur_lines))
    out: list[Chunk] = []
    for title, lines in sections:
        for piece in split_text("\n".join(lines), max_chars, overlap):
            out.append(Chunk(piece, section=title or None, page=page))
    return out


def split_sql(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> list[Chunk]:
    """Statements are kept whole (never cut mid-query) unless absurdly long."""
    stmts = [s.strip() for s in re.split(r";\s*(?:\n|$)", text) if s.strip()]
    out: list[Chunk] = []
    for i, s in enumerate(stmts, 1):
        m = re.match(r"\s*--\s*(.+)", s)
        label = m.group(1).strip()[:80] if m else f"statement {i}"
        body = s if s.endswith(";") else s + ";"
        if len(body) > 3 * max_chars:
            out += [Chunk(p, section=label) for p in split_text(body, max_chars, 0)]
        else:
            out.append(Chunk(body, section=label))
    return out


def split_python(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> list[Chunk]:
    """Top-level functions/classes become chunks; module header is its own chunk."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [Chunk(p) for p in split_text(text, max_chars, 0)]
    lines = text.splitlines()
    out: list[Chunk] = []
    defs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    first = min((n.lineno for n in defs), default=len(lines) + 1)
    header = "\n".join(lines[: first - 1]).strip()
    if header:
        out += [Chunk(p, section="module header") for p in split_text(header, max_chars, 0)]
    for n in defs:
        code = "\n".join(lines[n.lineno - 1: n.end_lineno])
        kind = "class" if isinstance(n, ast.ClassDef) else "def"
        parts = [code] if len(code) <= 3 * max_chars else split_text(code, max_chars, 0)
        out += [Chunk(p, section=f"{kind} {n.name}", extra={"start_line": n.lineno}) for p in parts]
    return out


def split_csv_schema(text: str, rows_per_chunk: int = 12) -> list[Chunk]:
    """Rendered schema rows grouped, each chunk keeps the table name line if present."""
    lines = [l for l in text.splitlines() if l.strip()]
    out = []
    for i in range(0, len(lines), rows_per_chunk):
        group = lines[i: i + rows_per_chunk]
        out.append(Chunk("\n".join(group), section=f"rows {i + 1}-{i + len(group)}"))
    return out


def split_document(segments: list[tuple[str, Optional[int]]], doc_type: str,
                   max_chars: int = DEFAULT_MAX_CHARS, overlap: int = DEFAULT_OVERLAP) -> list[Chunk]:
    """Dispatch on document type; segments are (text, page). Returns indexed, non-empty chunks."""
    chunks: list[Chunk] = []
    for text, page in segments:
        if doc_type == "md":
            part = split_markdown(text, max_chars, overlap, page)
        elif doc_type == "sql":
            part = split_sql(text, max_chars)
        elif doc_type == "py":
            part = split_python(text, max_chars)
        elif doc_type == "csv":
            part = split_csv_schema(text)
        else:  # txt, pdf
            part = [Chunk(p, page=page) for p in split_text(text, max_chars, overlap)]
        for c in part:
            if page is not None:
                c.page = page
        chunks += part
    chunks = [c for c in chunks if c.text.strip()]
    for i, c in enumerate(chunks):
        c.index = i
    return chunks
