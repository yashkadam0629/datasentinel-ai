"""Static safety scanning for LLM-proposed code, plus approved-path enforcement."""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Iterable, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_APPROVED_ROOTS = [BASE_DIR / "pipelines", BASE_DIR / "airflow" / "dags"]

_SQL_FORBIDDEN = ["DROP", "DELETE", "TRUNCATE", "ALTER", "ATTACH", "DETACH", "PRAGMA", "INSERT",
                  "UPDATE", "CREATE", "GRANT", "REVOKE", "REPLACE", "VACUUM", "EXEC", "EXECUTE"]
_PY_BAD_IMPORTS = {"subprocess", "shutil", "socket", "requests", "urllib", "http", "ctypes", "pickle", "os", "sys"}
_PY_BAD_CALLS = {"eval", "exec", "compile", "__import__", "open", "input"}


def strip_sql_noise(sql: str) -> str:
    """Remove comments and string literals before keyword scanning."""
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def scan_code_safety(code: str, language: str) -> list[str]:
    """Return a list of findings; empty means nothing forbidden was found."""
    findings: list[str] = []
    if language == "sql":
        cleaned = strip_sql_noise(code)
        for kw in _SQL_FORBIDDEN:
            if re.search(rf"\b{kw}\b", cleaned, re.I):
                findings.append(f"Forbidden SQL keyword: {kw}")
        return findings
    if language == "python":
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return [f"Python could not be parsed: {exc.msg} (line {exc.lineno})"]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.split(".")[0] in _PY_BAD_IMPORTS:
                        findings.append(f"Forbidden import: {a.name}")
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in _PY_BAD_IMPORTS:
                findings.append(f"Forbidden import: {node.module}")
            elif isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name) and fn.id in _PY_BAD_CALLS:
                    findings.append(f"Forbidden call: {fn.id}()")
                elif isinstance(fn, ast.Attribute) and fn.attr in {"system", "popen", "remove", "rmdir", "unlink", "rmtree", "kill"}:
                    findings.append(f"Forbidden call: .{fn.attr}()")
        return findings
    return [f"Unsupported language: {language}"]


def is_approved_path(path: str | Path, roots: Optional[Iterable[Path]] = None) -> bool:
    """True only if the resolved path lies inside an approved directory."""
    resolved = Path(path).resolve()
    for root in (roots if roots is not None else DEFAULT_APPROVED_ROOTS):
        try:
            resolved.relative_to(Path(root).resolve())
            return True
        except ValueError:
            continue
    return False
