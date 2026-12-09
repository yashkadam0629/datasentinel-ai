"""Deterministic log parsing: tracebacks, failed tasks, error categories. No pydantic/LLM."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

# Ordered by priority: more specific categories first, generic python_error last.
CATEGORY_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("db_connection", re.compile(
        r"could not connect|connection refused|can'?t connect|unable to connect|connection (?:timed out|reset)"
        r"|server closed the connection|no route to host|OperationalError.*connect", re.I)),
    ("sql_error", re.compile(
        r"sqlite3\.(?:Operational|Programming)Error|syntax error|no such (?:table|column)|ambiguous column"
        r"|ProgrammingError|UndefinedColumn|UndefinedTable|SQL error", re.I)),
    ("schema_mismatch", re.compile(
        r"schema mismatch|unexpected column|missing column|columns? .{0,60}not found|KeyError: ['\"]"
        r"|expected columns|column count", re.I)),
    ("timeout", re.compile(
        r"TimeoutError|timed out|execution timeout|exceeded (?:the )?(?:time|timeout)|AirflowTaskTimeout"
        r"|DagRunTimeout", re.I)),
    ("data_type", re.compile(
        r"could not convert|invalid literal|cannot convert|ParserError|unsupported operand|TypeError"
        r"|ValueError: .*(?:dtype|type)", re.I)),
    ("file_not_found", re.compile(r"FileNotFoundError|No such file or directory", re.I)),
    ("permission", re.compile(r"PermissionError|permission denied", re.I)),
    ("memory", re.compile(r"MemoryError|out of memory", re.I)),
]
GENERIC_ERROR = re.compile(r"\b\w+(?:Error|Exception)\b:|Traceback \(most recent call last\)")
ERROR_LINE = re.compile(r"\b(?:ERROR|CRITICAL|FATAL|FAILED)\b")
TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)")
TASK_PATTERNS = [
    re.compile(r"Marking task as FAILED\.?\s*dag_id=\S+?,\s*task_id=(\w+)"),
    re.compile(r"task_id[=:\s]+['\"]?(\w+)"),
    re.compile(r"\[([\w\-]+)\]\s+(?:ERROR|FAILED|CRITICAL)"),
    re.compile(r"Task (\w+) failed"),
]


@dataclass
class ParsedLog:
    error_category: str = "no_error_found"
    failed_task: Optional[str] = None
    error_message: str = ""
    traceback: str = ""
    timestamp: Optional[datetime] = None
    category_counts: dict[str, int] = field(default_factory=dict)
    error_lines: list[str] = field(default_factory=list)
    confidence: float = 0.0


def _classify(text: str) -> Optional[str]:
    for cat, pat in CATEGORY_PATTERNS:
        if pat.search(text):
            return cat
    return None


LOG_PREFIX = re.compile(r"^\s*\[?\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")


def _extract_traceback(lines: list[str]) -> tuple[str, Optional[int], str]:
    """Return (traceback text, index of exception's first line, full exception text).

    Exception messages can span several lines (e.g. a SQL error echoing the query), so the
    exception block runs until the next timestamped log line.
    """
    idx = [i for i, l in enumerate(lines) if "Traceback (most recent call last)" in l]
    if not idx:
        return "", None, ""
    start, end = idx[-1], idx[-1] + 1
    while end < len(lines) and (lines[end].startswith((" ", "\t")) or not lines[end].strip()):
        end += 1
    if end >= len(lines):
        return "\n".join(lines[start:end]), None, ""
    exc_start, exc_end = end, end + 1
    while exc_end < len(lines) and not LOG_PREFIX.match(lines[exc_end]):
        exc_end += 1
    return "\n".join(lines[start:exc_end]), exc_start, "\n".join(lines[exc_start:exc_end])


def _timestamp_near(lines: list[str], idx: int) -> Optional[datetime]:
    for i in range(idx, -1, -1):
        m = TS_RE.search(lines[i])
        if m:
            try:
                dt = datetime.fromisoformat(m.group(1).replace(",", ".").replace(" ", "T"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return None
    return None


def parse_logs(text: str) -> ParsedLog:
    """Parse raw execution logs into a structured finding."""
    lines = (text or "").splitlines()
    if not lines:
        return ParsedLog(error_category="no_logs")
    tb, exc_idx, exc_block = _extract_traceback(lines)
    error_idx = [i for i, l in enumerate(lines) if ERROR_LINE.search(l) or GENERIC_ERROR.search(l)]
    if not tb and not error_idx:
        return ParsedLog(error_category="no_error_found")

    relevant = set(error_idx)
    if exc_idx is not None:
        relevant.update(range(max(0, exc_idx - 1), exc_idx + 1))
    rel_lines = [lines[i] for i in sorted(relevant)]
    counts: Counter = Counter()
    for l in rel_lines:
        counts[_classify(l) or ("python_error" if GENERIC_ERROR.search(l) else "other")] += 1

    exc_text = exc_block if exc_idx is not None else ""
    category = _classify(exc_text) or next(
        (c for c, _ in CATEGORY_PATTERNS if counts.get(c)), None) or (
        "python_error" if tb or counts.get("python_error") else "unknown")

    anchor = exc_idx if exc_idx is not None else min(error_idx)
    message = lines[anchor].strip()
    if exc_text:  # prefer the exception line that carries the classified cause
        pat = dict(CATEGORY_PATTERNS).get(category)
        hit = next((l for l in exc_text.splitlines() if pat and pat.search(l)), None)
        message = (hit or exc_text.splitlines()[0]).strip()
    task = None
    for i in range(anchor, -1, -1):
        for pat in TASK_PATTERNS:
            m = pat.search(lines[i])
            if m:
                task = m.group(1)
                break
        if task:
            break
    if task is None:
        for l in lines[anchor:]:
            m = TASK_PATTERNS[0].search(l)
            if m:
                task = m.group(1)
                break

    conf = 0.9 if tb and category not in ("python_error", "unknown") else 0.7 if tb or category != "unknown" else 0.4
    return ParsedLog(category, task, message, tb, _timestamp_near(lines, anchor),
                     dict(counts), rel_lines[:20], conf)
