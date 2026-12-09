"""Agent 9: Post-Execution Monitoring. Verifies a fix against a REAL subsequent execution.

Never claims resolution without an observed run: fix stage becomes 'verified' only here.
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from agents.base_agent import BaseAgent
from agents.shared_state import CheckResult, FixStage, PostExecutionReport, WorkflowState
from services.anomaly_detection import Thresholds, detect_all
from validation.quality_rules import generic_rules, run_rules


class PostExecutionAgent(BaseAgent):
    name = "post_execution"
    display_name = "Post-Execution Agent"

    def __init__(self, default_thresholds: dict | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.default_thresholds = default_thresholds or {}

    def _run(self, state: WorkflowState) -> dict[str, Any]:
        nxt = state.get("next_execution")
        fix = dict(state.get("fix") or {})
        if fix.get("stage") != FixStage.APPLIED.value:
            raise ValueError("Post-execution verification requires an applied fix")
        if not nxt:
            rep = PostExecutionReport(summary="Fix applied but no subsequent execution observed yet. NOT verified.")
            return {"post_execution": rep.model_dump(mode="json"), "status": "awaiting_post_execution",
                    "_message": "Waiting for the next pipeline execution; fix is not verified"}

        th = Thresholds.from_dict(self.default_thresholds, state.get("thresholds"))
        self.track_tool("detect_all")
        dets = detect_all(nxt, state.get("history", []), th)
        original_types = {a["anomaly_type"] for a in state.get("anomalies", [])}
        recurring = [d for d in dets if d.anomaly_type in original_types]
        new = [d for d in dets if d.anomaly_type not in original_types]

        checks = [
            CheckResult(name="execution_succeeded", passed=nxt.get("status") == "success", critical=True,
                        detail=f"Run status: {nxt.get('status')}"),
            CheckResult(name="original_anomaly_resolved", passed=not recurring, critical=True,
                        detail="Original anomaly no longer detected" if not recurring
                        else "; ".join(f"{d.anomaly_type} still present ({d.deviation_pct:+.1f}%)" if d.deviation_pct is not None
                                       else d.anomaly_type for d in recurring)),
            CheckResult(name="no_new_anomalies", passed=not new, critical=True,
                        detail="No new anomalies" if not new else "; ".join(d.anomaly_type for d in new)),
        ]
        out = (state.get("artifacts") or {}).get("next_output_csv")
        if out:
            self.track_tool("read_csv")
            df = pd.read_csv(out)
            rules = [r for r in (state.get("quality_rules") or []) if r.get("dataset", "output") == "output"] or generic_rules(df)
            for r in run_rules(df, rules):
                if r.critical or not r.passed:
                    checks.append(CheckResult(name=f"quality:{r.name}", passed=r.passed, critical=r.critical, detail=r.detail))

        verified = all(c.passed for c in checks if c.critical)
        new_problems = [c.detail for c in checks if not c.passed and c.name != "original_anomaly_resolved"]
        summary = ("Fix verified: next execution is healthy and the original anomaly is resolved." if verified
                   else "Verification FAILED: " + "; ".join(c.detail for c in checks if c.critical and not c.passed)
                   + ". Consider rolling back the applied fix.")
        rep = PostExecutionReport(execution_id=nxt.get("id"), anomaly_resolved=not recurring and nxt.get("status") == "success",
                                  new_problems=new_problems, checks=checks, summary=summary)
        if verified:
            fix["stage"] = FixStage.VERIFIED.value
        return {"post_execution": rep.model_dump(mode="json"), "fix": fix,
                "status": "resolved" if verified else "verification_failed", "_message": summary}
