"""Agent 7: Validation. Runs the proposed fix in a sandbox and compares before vs after.

A fix passes only if every CRITICAL check passes. All figures (what-if included) come from
real sandbox runs, never from an LLM.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pandas as pd

from agents.base_agent import BaseAgent
from agents.shared_state import CheckResult, FixProposal, FixStage, ValidationReport, WorkflowState
from integrations.sandbox_executor import DockerPythonSandbox, SandboxUnavailableError, check_python_syntax
from integrations.sql_executor import SQLExecutionError, SQLSandbox
from validation.code_safety import scan_code_safety
from validation.quality_rules import compute_score, generic_rules, run_rules
from validation.regression_tests import compare_frames
from validation.schema_validator import schema_ok

CONFIDENCE_DISCLAIMER = ("Confidence is an evidence-based estimate combining root-cause evidence, documentation, "
                         "logs, history and validation results. It is not a guarantee.")


def compute_fix_confidence(rc: dict, rag: dict, logs: dict, report: ValidationReport) -> dict[str, Any]:
    docs = sum(1 for c in rag.get("chunks", []) if not c.get("flagged") and c.get("relevance", 0) >= 0.5)
    hist = any(i.get("category") == rc.get("category") for i in rag.get("similar_incidents", []))
    total = len(report.checks)
    passed = sum(c.passed for c in report.checks)
    parts = {
        "root_cause_evidence": round(0.35 * rc.get("confidence", 0), 3),
        "documentation": round(0.15 * min(docs, 2) / 2, 3),
        "logs": round(0.10 * logs.get("confidence", 0), 3),
        "historical_incidents": 0.10 if hist else 0.0,
        "validation": 0.0 if (report.critical_failed or not total) else round(0.30 * passed / total, 3),
    }
    return {"score": round(sum(parts.values()), 2), "components": parts, "disclaimer": CONFIDENCE_DISCLAIMER}


class ValidationAgent(BaseAgent):
    name = "validation"
    display_name = "Validation Agent"

    def __init__(self, sql_sandbox: Optional[SQLSandbox] = None,
                 py_sandbox: Optional[DockerPythonSandbox] = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.sql = sql_sandbox or SQLSandbox()
        self.py = py_sandbox or DockerPythonSandbox()

    def _run(self, state: WorkflowState) -> dict[str, Any]:
        fix_dict = state.get("fix")
        if not fix_dict:
            raise ValueError("state['fix'] is required")
        fix = FixProposal.model_validate(fix_dict)
        art = state.get("artifacts") or {}
        rules = [r for r in (state.get("quality_rules") or []) if r.get("dataset", "output") == "output"]
        checks: list[CheckResult] = []
        warnings: list[str] = []
        before_m: dict[str, Any] = {}
        after_m: dict[str, Any] = {}
        what_if: dict[str, Any] = {}

        findings = scan_code_safety(fix.proposed_code, fix.language)
        checks.append(CheckResult(name="code_safety", passed=not findings, critical=True,
                                  detail="; ".join(findings) or "No forbidden constructs"))
        if findings:
            return self._finish(state, fix, checks, warnings, before_m, after_m, what_if)

        if fix.language == "sql":
            self._validate_sql(fix, art, rules, state, checks, warnings, before_m, after_m, what_if)
        else:
            self._validate_python(fix, art, checks)
        return self._finish(state, fix, checks, warnings, before_m, after_m, what_if)

    # ---- SQL ---------------------------------------------------------------------------
    def _validate_sql(self, fix, art, rules, state, checks, warnings, before_m, after_m, what_if) -> None:
        tables = {n: pd.read_csv(p) for n, p in (art.get("tables") or {}).items()}
        self.track_tool("load_tables")
        ok, msg = self.sql.check_syntax(fix.proposed_code, {n: list(d.columns) for n, d in tables.items()})
        checks.append(CheckResult(name="sql_syntax", passed=ok, critical=True, detail=msg))
        if not ok:
            return
        self.track_tool("sandbox_sql")
        try:
            after = self.sql.run(fix.proposed_code, tables)
            checks.append(CheckResult(name="sandbox_execution", passed=True, critical=True,
                                      detail=f"Corrected SQL ran in sandbox ({len(after):,} rows)"))
        except SQLExecutionError as exc:
            checks.append(CheckResult(name="sandbox_execution", passed=False, critical=True, detail=str(exc)))
            return
        try:
            before = self.sql.run(fix.original_code, tables)
        except SQLExecutionError as exc:
            before = None
            warnings.append(f"Original SQL could not run in sandbox ({exc}); no regression baseline")

        key = art.get("row_key") or art.get("key_column")
        r_after = rules or generic_rules(after)
        after_m.update(rows=len(after), columns=list(after.columns), quality_score=compute_score(run_rules(after, r_after)))
        if before is not None:
            before_m.update(rows=len(before), columns=list(before.columns),
                            quality_score=compute_score(run_rules(before, rules or generic_rules(before))))
            cmp = compare_frames(before, after, key)
            checks.append(CheckResult(name="row_count_not_reduced", passed=len(after) >= len(before), critical=True,
                                      detail=f"{len(before):,} -> {len(after):,} rows"))
            checks.append(CheckResult(name="no_columns_lost", passed=not cmp["columns_removed"], critical=True,
                                      detail=f"Removed columns: {cmp['columns_removed']}" if cmp["columns_removed"] else "All original columns kept"))
            if key:
                checks.append(CheckResult(name="no_keys_lost", passed=cmp["keys_only_in_before"] == 0, critical=True,
                                          detail=f"{cmp['keys_only_in_before']} keys present before but missing after"))
                checks.append(CheckResult(name="no_new_duplicate_keys",
                                          passed=cmp["duplicate_keys_after"] <= cmp["duplicate_keys_before"], critical=True,
                                          detail=f"Duplicate keys {cmp['duplicate_keys_before']} -> {cmp['duplicate_keys_after']}"))
                changed = cmp["changed_cells_in_common_rows"]
                checks.append(CheckResult(name="existing_values_unchanged", passed=changed == 0, critical=False,
                                          detail=f"{changed} cell(s) changed in rows present in both outputs"))
                if changed:
                    warnings.append(f"{changed} existing cell value(s) changed; review the diff")
            before_m.update(duplicate_keys=cmp.get("duplicate_keys_before"))
            after_m.update(duplicate_keys=cmp.get("duplicate_keys_after"))

        ok_schema, smsg = schema_ok(art.get("expected_columns"), list(after.columns))
        checks.append(CheckResult(name="schema_valid", passed=ok_schema, critical=True, detail=smsg))
        for r in run_rules(after, r_after):
            if r.critical:
                checks.append(CheckResult(name=f"rule:{r.name}", passed=r.passed, critical=True, detail=r.detail))
        expected = art.get("expected_output_rows")
        tol = (state.get("thresholds") or {}).get("record_drop_medium_pct", 10.0)
        if expected:
            dev = (len(after) - expected) / expected * 100
            checks.append(CheckResult(name="output_near_expected_rows", passed=abs(dev) <= tol, critical=True,
                                      detail=f"{len(after):,} rows vs expected {expected:,} ({dev:+.2f}%, tolerance {tol}%)"))
        else:
            warnings.append("No expected_output_rows configured; recovery target not checked")

        nulls_new = {c: int(after[c].isna().sum()) - (int(before[c].isna().sum()) if before is not None and c in before else 0)
                     for c in after.columns}
        risks = [f"{v:,} additional NULL value(s) in '{c}'" for c, v in nulls_new.items() if v > 0]
        what_if.update(current_output_rows=len(before) if before is not None else None, proposed_output_rows=len(after),
                       expected_output_rows=expected, risks=risks,
                       source="real sandbox execution on test datasets")

    # ---- Python --------------------------------------------------------------------------
    def _validate_python(self, fix, art, checks) -> None:
        ok, msg = check_python_syntax(fix.proposed_code)
        checks.append(CheckResult(name="python_syntax", passed=ok, critical=True, detail=msg))
        if not ok:
            return
        try:
            self.track_tool("sandbox_python")
            res = self.py.run(fix.proposed_code, {Path(p).name: Path(p).read_bytes()
                                                   for p in (art.get("tables") or {}).values()})
            checks.append(CheckResult(name="sandbox_execution", passed=res.exit_code == 0, critical=True,
                                      detail="Ran in Docker sandbox" if res.exit_code == 0 else (res.stderr[-300:] or "non-zero exit")))
        except SandboxUnavailableError as exc:
            checks.append(CheckResult(name="sandbox_execution", passed=False, critical=True, detail=str(exc)))

    # ---- result assembly -----------------------------------------------------------------
    def _finish(self, state, fix, checks, warnings, before_m, after_m, what_if) -> dict[str, Any]:
        report = ValidationReport(checks=checks, before_metrics=before_m, after_metrics=after_m,
                                  warnings=warnings).recompute()
        conf = compute_fix_confidence(state.get("root_cause") or {}, state.get("rag_evidence") or {},
                                      state.get("log_findings") or {}, report)
        report.confidence_breakdown = conf
        fix.what_if, fix.confidence = what_if, conf["score"]
        if report.passed:
            fix.stage = FixStage.VALIDATED
        n_ok = sum(c.passed for c in checks)
        msg = f"Passed {n_ok} of {len(checks)} validation checks" + ("" if report.passed else " (critical failure; fix blocked)")
        return {"validation": report.model_dump(mode="json"), "fix": fix.model_dump(mode="json"),
                "status": "validated" if report.passed else "validation_failed", "_message": msg}
