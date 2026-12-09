"""Great Expectations engine for the data-quality rules (optional; select with QUALITY_ENGINE=great_expectations).

The project's rules are plain dicts (see quality_rules.py). This adapter translates each rule into the
matching Great Expectations *expectation*, lets GE evaluate it, and converts the answer back to the same
`RuleResult` the rest of the platform uses, so agents do not care which engine ran.

Honest limits
* A rule is evaluated by GE only where GE can express it exactly. Rules GE has no equivalent for
  (`dtype`, and non-numeric data in a numeric range rule) fall back to the pandas engine, and the result's
  detail says so ("[pandas fallback]").
* Failing counts for uniqueness rules differ in meaning: GE counts every row that shares a value (including
  the first occurrence); the pandas engine counts only the extra copies. Pass/fail always agrees.
* Blank strings count as null in this platform; GE does not, so strings are normalised before not-null rules.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Iterable, Optional

import pandas as pd

from validation.quality_rules import EMAIL_RE, RuleResult, _evaluate, _null_mask, _pct

logger = logging.getLogger(__name__)
_lock = threading.Lock()          # GE contexts are not documented as thread-safe; evaluate one dataframe at a time
_ctx: Optional[tuple[Any, Any]] = None


def available() -> bool:
    try:
        import great_expectations  # noqa: F401
        return True
    except ImportError:
        return False


def _batch_definition():
    """One ephemeral GE context for the whole process (building it per call is slow)."""
    global _ctx
    if _ctx is None:
        import great_expectations as gx
        ctx = gx.get_context(mode="ephemeral")
        try:
            ctx.variables.progress_bars = {"globally": False, "metric_calculations": False, "profilers": False}
        except Exception:  # noqa: BLE001 - cosmetic only
            pass
        source = ctx.data_sources.add_pandas("datasentinel")
        asset = source.add_dataframe_asset("frame")
        _ctx = (ctx, asset.add_batch_definition_whole_dataframe("whole"))
    return _ctx[1]


def _expectation(rule: dict[str, Any], df: pd.DataFrame):
    """Map a platform rule to a GE expectation, or None when GE cannot express it exactly."""
    import great_expectations.expectations as gxe
    t, col = rule["type"], rule.get("column")
    if t == "required_columns":
        return gxe.ExpectTableColumnsToMatchSet(column_set=list(rule["columns"]), exact_match=False)
    if t == "row_count_min":
        return gxe.ExpectTableRowCountToBeBetween(min_value=int(rule["value"]))
    if t == "no_duplicate_rows":
        return gxe.ExpectCompoundColumnsToBeUnique(column_list=list(df.columns)) if len(df.columns) else None
    if col not in df.columns:
        return None   # missing column: the pandas evaluator reports it as a schema problem
    if t == "not_null":
        return gxe.ExpectColumnValuesToNotBeNull(column=col, mostly=max(0.0, 1.0 - float(rule.get("max_null_pct", 0.0)) / 100.0))
    if t == "unique":
        return gxe.ExpectColumnValuesToBeUnique(column=col)
    if t == "greater_than":
        return gxe.ExpectColumnValuesToBeBetween(column=col, min_value=rule["value"], strict_min=True)
    if t == "between":
        return gxe.ExpectColumnValuesToBeBetween(column=col, min_value=rule["min"], max_value=rule["max"])
    if t in ("regex", "email"):
        pattern = EMAIL_RE if t == "email" else rule["pattern"]
        return gxe.ExpectColumnValuesToMatchRegex(column=col, regex=f"^(?:{pattern})")   # same start-anchored semantics as re.match
    if t == "allowed_values":
        return gxe.ExpectColumnValuesToBeInSet(column=col, value_set=list(rule["values"]))
    return None   # dtype and anything unknown


def _numeric_rule_is_safe(df: pd.DataFrame, rule: dict[str, Any]) -> bool:
    """GE's numeric range check cannot score non-numeric text, which the platform treats as a failure."""
    if rule["type"] not in ("greater_than", "between"):
        return True
    s = df[rule["column"]].dropna()
    return bool(pd.api.types.is_numeric_dtype(s)) or not len(s)


def _normalise(df: pd.DataFrame, rules: list[dict[str, Any]]) -> pd.DataFrame:
    """Blank/whitespace strings are null for the platform; make that true for GE's not-null check too."""
    cols = {r["column"] for r in rules if r["type"] == "not_null" and r.get("column") in df.columns}
    if not cols:
        return df
    out = df.copy()
    for c in cols:
        out[c] = out[c].mask(_null_mask(out[c]))
    return out


def _summarise(rule: dict[str, Any], result: Any, total: int) -> tuple[bool, int, str]:
    r, t = result.result or {}, rule["type"]
    passed = bool(result.success)
    if t == "required_columns":
        missing = sorted(set(rule["columns"]) - set(r.get("observed_value") or []))
        return passed, len(missing), f"Missing columns: {missing}" if missing else "All required columns present"
    if t == "row_count_min":
        n = int(r.get("observed_value", total))
        return passed, 0 if passed else max(0, int(rule["value"]) - n), f"{n} rows (minimum {rule['value']})"
    bad = int(r.get("unexpected_count") or 0)
    labels = {"not_null": "null/blank values", "unique": "rows sharing a duplicated value", "greater_than": f"values <= {rule.get('value')}",
              "between": f"values outside [{rule.get('min')}, {rule.get('max')}]", "regex": "values not matching format",
              "email": "values not matching format", "allowed_values": "values outside allowed set",
              "no_duplicate_rows": "rows that are part of a duplicate group"}
    if t == "not_null":
        allowed = float(rule.get("max_null_pct", 0.0))
        return passed, bad, f"{bad} {labels[t]} ({_pct(bad, total)}%, allowed {allowed}%)"
    return passed, bad, f"{bad} {labels.get(t, 'failing values')}"


def run_rules_ge(df: pd.DataFrame, rules: Iterable[dict[str, Any]]) -> list[RuleResult]:
    """Same contract as quality_rules.run_rules, evaluated by Great Expectations where possible."""
    rules = list(rules)
    data = _normalise(df, rules)
    results: list[RuleResult] = []
    with _lock:
        batch = _batch_definition().get_batch(batch_parameters={"dataframe": data})
        for rule in rules:
            name = rule.get("name") or f"{rule['type']}:{rule.get('column', '*')}"
            critical = bool(rule.get("critical", False))
            try:
                exp = _expectation(rule, data) if _numeric_rule_is_safe(data, rule) else None
                if exp is None:
                    passed, n, detail = _evaluate(df, rule)
                    detail += " [pandas fallback]"
                else:
                    passed, n, detail = _summarise(rule, batch.validate(exp), len(df))
                    detail += " [great_expectations]"
            except Exception as exc:  # noqa: BLE001 - one failing rule must never break the run
                logger.warning("GE evaluation of %s failed (%s); using pandas", name, exc)
                try:
                    passed, n, detail = _evaluate(df, rule)
                    detail += " [pandas fallback]"
                except Exception as exc2:  # noqa: BLE001
                    passed, n, detail = False, 0, f"Rule could not be evaluated: {exc2}"
            results.append(RuleResult(name, rule["type"], rule.get("column"), passed, critical, detail, n, _pct(n, len(df))))
    return results
