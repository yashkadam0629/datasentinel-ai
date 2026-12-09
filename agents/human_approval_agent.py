"""Agent 8: Human Approval (human-in-the-loop). Nothing is applied without an explicit approval."""
from __future__ import annotations

from typing import Any, Optional

from agents.base_agent import BaseAgent
from agents.code_debugging_agent import make_diff
from agents.shared_state import ApprovalDecision, FixStage, WorkflowState
from validation.code_safety import scan_code_safety

ALLOWED_ROLES = {"admin", "engineer"}
DECISIONS = {"approve", "reject", "regenerate", "manual_edit"}


class ApprovalError(Exception):
    """The decision violates an approval rule (stale version, validation not passed, ...)."""


class ApprovalNotAllowed(ApprovalError):
    """The user's role may not decide on fixes."""


class HumanApprovalAgent(BaseAgent):
    name = "human_approval"
    display_name = "Approval Agent"

    def _run(self, state: WorkflowState) -> dict[str, Any]:
        """Prepare the review package shown to the human. Does not decide anything."""
        fix, val = state.get("fix"), state.get("validation")
        if not fix or not val:
            raise ValueError("A validated fix is required before requesting approval")
        can_approve = bool(val["passed"]) and not val["critical_failed"] and fix["stage"] == FixStage.VALIDATED.value
        request = {
            "problem": state.get("anomaly"), "root_cause": state.get("root_cause"),
            "original_code": fix["original_code"], "proposed_code": fix["proposed_code"], "diff": fix["diff"],
            "explanation": fix["explanation"], "validation": val, "what_if": fix.get("what_if", {}),
            "confidence": fix.get("confidence"), "fix_version": fix["version"],
            "potential_impact": (state.get("root_cause") or {}).get("impact", ""),
            "allowed_actions": (["approve"] if can_approve else []) + ["reject", "regenerate", "manual_edit"],
        }
        status = "awaiting_approval" if can_approve else "escalated"
        msg = ("Fix ready for review; waiting for human approval" if can_approve
               else "Validation did not pass; approval is blocked and the incident is escalated")
        return {"approval_request": request, "status": status, "_message": msg}

    def apply_decision(self, state: WorkflowState, decision: ApprovalDecision, user_role: str,
                       edited_code: Optional[str] = None) -> dict[str, Any]:
        """Apply a human decision to the workflow state, enforcing every approval rule."""
        if user_role not in ALLOWED_ROLES:
            raise ApprovalNotAllowed(f"Role '{user_role}' may not approve or reject fixes")
        if decision.decision not in DECISIONS:
            raise ApprovalError(f"Unknown decision: {decision.decision}")
        fix, val = dict(state.get("fix") or {}), state.get("validation") or {}
        if not fix:
            raise ApprovalError("No fix to decide on")
        if decision.fix_version != fix["version"]:
            raise ApprovalError(f"Stale decision: fix is v{fix['version']}, decision was for v{decision.fix_version}")

        update: dict[str, Any] = {"approval": decision.model_dump(mode="json")}
        d = decision.decision
        if d == "approve":
            if not val.get("passed") or val.get("critical_failed") or fix["stage"] != FixStage.VALIDATED.value:
                raise ApprovalError("Cannot approve: the fix has not passed all critical validation checks")
            fix["stage"] = FixStage.APPROVED.value
            update.update(fix=fix, status="approved")
        elif d == "reject":
            fix["stage"] = FixStage.REJECTED.value
            update.update(fix=fix, status="rejected")
        elif d == "regenerate":
            retries = state.get("retry_count", 0) + 1
            over = retries > state.get("max_retries", 2)
            update.update(retry_count=retries, status="escalated" if over else "regenerate_requested")
            if over:
                update["errors"] = ["human_approval: retry limit reached; escalating to a human engineer"]
        else:  # manual_edit
            if not edited_code or not edited_code.strip():
                raise ApprovalError("manual_edit requires edited code")
            findings = scan_code_safety(edited_code, fix["language"])
            if findings:
                raise ApprovalError(f"Edited code rejected by safety scan: {findings}")
            fix.update(proposed_code=edited_code, version=fix["version"] + 1, stage=FixStage.GENERATED.value,
                       diff=make_diff(fix["original_code"], edited_code), edited_by_human=True,
                       what_if={}, confidence=0.0)
            update.update(fix=fix, validation=None, status="revalidate")
        update["events"] = [self._event(state, "success", f"Decision recorded: {d} (fix v{decision.fix_version})",
                                        data={"user_id": decision.user_id, "reason": decision.reason})]
        return update
