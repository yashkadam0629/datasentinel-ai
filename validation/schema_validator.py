"""Schema comparison helpers."""
from __future__ import annotations

from typing import Optional, Sequence


def compare_schemas(expected: Sequence[str], actual: Sequence[str]) -> dict[str, list[str]]:
    return {"missing": [c for c in expected if c not in actual],
            "unexpected": [c for c in actual if c not in expected]}


def schema_ok(expected: Optional[Sequence[str]], actual: Sequence[str]) -> tuple[bool, str]:
    if expected is None:
        return True, "No expected schema configured"
    d = compare_schemas(expected, actual)
    ok = not d["missing"] and not d["unexpected"]
    return ok, "Schema matches" if ok else f"Missing: {d['missing']}; unexpected: {d['unexpected']}"
