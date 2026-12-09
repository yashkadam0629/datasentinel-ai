"""Pandas-based data quality rule engine (no pydantic). Never modifies the data.

Rule dict: {"type": ..., "column": ..., "critical": bool, "name": optional, ...params}
Types: not_null(max_null_pct), unique, greater_than(value), between(min,max), regex(pattern),
email, dtype(expected), allowed_values(values), required_columns(columns),
row_count_min(value), no_duplicate_rows.
A rule may set "dataset": "source" to run against the input dataset instead of the output.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Iterable

import pandas as pd

EMAIL_RE = r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$"


@dataclass
class RuleResult:
    name: str
    rule_type: str
    column: str | None
    passed: bool
    critical: bool
    detail: str
    failing_count: int = 0
    failing_pct: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _null_mask(s: pd.Series) -> pd.Series:
    mask = s.isna()
    if s.dtype == object or str(s.dtype).startswith("str"):
        mask = mask | (s.astype(str).str.strip() == "")
    return mask


def _pct(n: int, total: int) -> float:
    return round(100.0 * n / total, 3) if total else 0.0


def _evaluate(df: pd.DataFrame, rule: dict[str, Any]) -> tuple[bool, int, str]:
    """Return (passed, failing_count, detail) for one rule."""
    rtype, col, total = rule["type"], rule.get("column"), len(df)

    if rtype == "required_columns":
        missing = [c for c in rule["columns"] if c not in df.columns]
        return (not missing, len(missing), f"Missing columns: {missing}" if missing else "All required columns present")
    if rtype == "row_count_min":
        ok = total >= rule["value"]
        return ok, 0 if ok else rule["value"] - total, f"{total} rows (minimum {rule['value']})"
    if rtype == "no_duplicate_rows":
        n = int(df.duplicated().sum())
        return n == 0, n, f"{n} fully duplicated rows"

    if col not in df.columns:
        return False, total, f"Column '{col}' not found (possible schema mismatch)"
    s = df[col]

    if rtype == "not_null":
        n = int(_null_mask(s).sum())
        max_pct = float(rule.get("max_null_pct", 0.0))
        return _pct(n, total) <= max_pct, n, f"{n} null/blank values ({_pct(n, total)}%, allowed {max_pct}%)"
    if rtype == "unique":
        n = int(s.dropna().duplicated().sum())
        return n == 0, n, f"{n} duplicate values"
    if rtype in ("greater_than", "between"):
        num = pd.to_numeric(s, errors="coerce")
        valid = s.notna()
        bad_type = int((valid & num.isna()).sum())
        if rtype == "greater_than":
            out = int((num <= rule["value"]).sum())
            msg = f"{out} values <= {rule['value']}"
        else:
            out = int(((num < rule["min"]) | (num > rule["max"])).sum())
            msg = f"{out} values outside [{rule['min']}, {rule['max']}]"
        n = out + bad_type
        return n == 0, n, msg + (f"; {bad_type} non-numeric" if bad_type else "")
    if rtype in ("regex", "email"):
        pattern = EMAIL_RE if rtype == "email" else rule["pattern"]
        vals = s.dropna().astype(str)
        n = int((~vals.str.match(pattern)).sum())
        return n == 0, n, f"{n} values not matching format"
    if rtype == "allowed_values":
        n = int((~s.dropna().isin(rule["values"])).sum())
        return n == 0, n, f"{n} values outside allowed set"
    if rtype == "dtype":
        exp, vals = rule["expected"], s.dropna()
        if exp in ("int", "float"):
            num = pd.to_numeric(vals, errors="coerce")
            n = int(num.isna().sum())
            if exp == "int":
                n += int(((num.dropna() % 1) != 0).sum())
        elif exp == "datetime":
            n = int(pd.to_datetime(vals, errors="coerce", format="mixed").isna().sum())
        else:
            n = 0
        return n == 0, n, f"{n} values not valid as {exp}"
    raise ValueError(f"Unknown rule type: {rtype}")


ENGINES = ("pandas", "great_expectations")
_engine = "pandas"


def set_engine(name: str) -> None:
    """Choose the engine used by run_rules() for the whole process (called once at startup from settings)."""
    global _engine
    if name not in ENGINES:
        raise ValueError(f"Unknown quality engine '{name}'. Choose one of {ENGINES}")
    if name == "great_expectations":
        from validation import ge_adapter
        if not ge_adapter.available():
            raise RuntimeError("QUALITY_ENGINE=great_expectations but the great-expectations package is not installed")
    _engine = name


def get_engine() -> str:
    return _engine


def run_rules(df: pd.DataFrame, rules: Iterable[dict[str, Any]], engine: str | None = None) -> list[RuleResult]:
    """Evaluate rules; an erroring rule is reported as failed, never raised."""
    if (engine or _engine) == "great_expectations":
        from validation.ge_adapter import run_rules_ge
        return run_rules_ge(df, rules)
    results = []
    for rule in rules:
        name = rule.get("name") or f"{rule['type']}:{rule.get('column', '*')}"
        try:
            passed, n, detail = _evaluate(df, rule)
        except Exception as exc:  # noqa: BLE001
            passed, n, detail = False, 0, f"Rule could not be evaluated: {exc}"
        results.append(RuleResult(name, rule["type"], rule.get("column"), passed,
                                  bool(rule.get("critical", False)), detail, n, _pct(n, len(df))))
    return results


def generic_rules(df: pd.DataFrame, max_null_pct: float = 5.0) -> list[dict[str, Any]]:
    """Sensible defaults when a pipeline defines no rules."""
    rules: list[dict[str, Any]] = [{"type": "no_duplicate_rows", "critical": False}]
    rules += [{"type": "not_null", "column": c, "max_null_pct": max_null_pct} for c in df.columns]
    return rules


def compute_score(results: list[RuleResult]) -> float:
    """Weighted pass rate 0-100 (critical rules weigh 3x)."""
    total = sum(3 if r.critical else 1 for r in results)
    if not total:
        return 100.0
    ok = sum((3 if r.critical else 1) for r in results if r.passed)
    return round(100.0 * ok / total, 2)


def column_stats(df: pd.DataFrame) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    for c in df.columns:
        s = df[c]
        item: dict[str, Any] = {"dtype": str(s.dtype), "null_pct": _pct(int(_null_mask(s).sum()), len(df)),
                                "unique": int(s.nunique(dropna=True))}
        if pd.api.types.is_numeric_dtype(s) and s.notna().any():
            item.update(min=float(s.min()), max=float(s.max()), mean=float(s.mean()))
        stats[c] = item
    return stats


def compare_to_baseline(stats: dict[str, Any], baseline: dict[str, Any],
                        tolerance_pct: float = 20.0) -> list[RuleResult]:
    """Flag numeric columns whose mean shifted beyond tolerance vs a stored baseline."""
    out = []
    for col, base in baseline.items():
        cur = stats.get(col)
        if not cur or "mean" not in base or "mean" not in cur or not base["mean"]:
            continue
        shift = abs(cur["mean"] - base["mean"]) / abs(base["mean"]) * 100
        out.append(RuleResult(f"distribution_drift:{col}", "distribution_drift", col, shift <= tolerance_pct,
                              False, f"Mean shifted {shift:.1f}% vs baseline", 0, 0.0))
    return out
