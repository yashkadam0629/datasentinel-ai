"""Agent 2: Data Quality. Deterministic pandas rules; never modifies source records."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pandas as pd

from agents.base_agent import BaseAgent
from agents.shared_state import CheckResult, DataQualityReport, WorkflowState
from validation.quality_rules import (RuleResult, column_stats, compare_to_baseline,
                                      compute_score, generic_rules, run_rules)

RECOMMENDATIONS = {
    "not_null": "Investigate the upstream source for missing '{c}' values. Do not delete records; quarantine and trace them.",
    "unique": "Duplicate '{c}' values found: check for join fan-out or repeated ingestion before deduplicating.",
    "greater_than": "Out-of-range '{c}' values: confirm against business rules with the data owner.",
    "between": "Out-of-range '{c}' values: confirm against business rules with the data owner.",
    "regex": "Invalid '{c}' format: validate at ingestion.",
    "email": "Invalid '{c}' format: validate at ingestion.",
    "dtype": "Type problems in '{c}': check the source schema and casting logic.",
    "required_columns": "Schema mismatch: compare the source schema with the documented schema.",
    "no_duplicate_rows": "Fully duplicated rows found: check for repeated ingestion.",
    "distribution_drift": "Distribution of '{c}' changed: verify upstream data and transformation logic.",
}


class DataQualityAgent(BaseAgent):
    name = "data_quality"
    display_name = "Data Quality Agent"

    def _run(self, state: WorkflowState) -> dict[str, Any]:
        art = state.get("artifacts") or {}
        if not art.get("output_csv"):
            raise ValueError("artifacts['output_csv'] is required")
        if not Path(art["output_csv"]).exists():
            return {"data_quality": None, "_message": "Run produced no output file; data quality checks skipped"}
        out_df = self._read(art["output_csv"])
        src_df = self._read(art["source_csv"]) if art.get("source_csv") else None

        rules = state.get("quality_rules") or generic_rules(out_df)
        out_rules = [r for r in rules if r.get("dataset", "output") == "output"]
        src_rules = [r for r in rules if r.get("dataset") == "source"]
        self.track_tool("run_rules")
        results: list[RuleResult] = run_rules(out_df, out_rules)
        if src_df is not None and src_rules:
            for r in run_rules(src_df, src_rules):
                r.name = f"source:{r.name}"
                results.append(r)
        stats = column_stats(out_df)
        if art.get("baseline_stats"):
            results += compare_to_baseline(stats, art["baseline_stats"])

        row_loss = self._row_loss(src_df, out_df, art)
        recs = self._recommendations(results, row_loss)
        to_check = lambda r: CheckResult(name=r.name, passed=r.passed, critical=r.critical, detail=r.detail)
        report = DataQualityReport(
            score=compute_score(results),
            passed_checks=[to_check(r) for r in results if r.passed],
            failed_checks=[to_check(r) for r in results if not r.passed],
            column_stats=stats, recommendations=recs, row_loss=row_loss)
        failed = [c.name for c in report.failed_checks]
        msg = f"Quality score {report.score}%; {len(failed)} failed check(s)"
        if failed:
            msg += ": " + ", ".join(failed[:3])
        if row_loss.get("lost_rows"):
            msg += f"; output has {row_loss['lost_rows']:,} fewer rows than source"
        return {"data_quality": report.model_dump(mode="json"), "_message": msg}

    def _read(self, path: str) -> pd.DataFrame:
        self.track_tool("read_csv")
        return pd.read_csv(Path(path))

    @staticmethod
    def _row_loss(src: Optional[pd.DataFrame], out: pd.DataFrame, art: dict) -> dict[str, Any]:
        """Evidence about rows lost between source and output (read-only analysis)."""
        if src is None:
            return {}
        info: dict[str, Any] = {"source_rows": len(src), "output_rows": len(out),
                                "lost_rows": max(0, len(src) - len(out))}
        key = art.get("key_column")
        if key and key in src.columns:
            info["source_null_keys"] = int(src[key].isna().sum())
            if key in out.columns:
                lost = set(src[key].dropna().astype(str)) - set(out[key].dropna().astype(str))
                info["lost_key_count"] = len(lost)
                info["lost_key_sample"] = sorted(lost)[:5]
            if art.get("lookup_csv"):
                lk = pd.read_csv(art["lookup_csv"])
                lk_key = art.get("lookup_key", key)
                known = set(lk[lk_key].dropna().astype(str))
                unmatched = src[key].dropna().astype(str).map(lambda v: v not in known)
                info["lookup_missing_rows"] = int(unmatched.sum())
                info["lookup_missing_keys"] = int(src.loc[unmatched.index[unmatched], key].nunique())
        return info

    @staticmethod
    def _recommendations(results: list[RuleResult], row_loss: dict) -> list[str]:
        recs = []
        for r in results:
            if not r.passed and r.rule_type in RECOMMENDATIONS:
                recs.append(RECOMMENDATIONS[r.rule_type].format(c=r.column or "*"))
        if row_loss.get("lost_rows"):
            recs.append("Output has fewer rows than source: compare join keys and filters in the transformation.")
        return list(dict.fromkeys(recs))
