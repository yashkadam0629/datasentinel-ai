"""LangGraph orchestration of the nine agents.

How agents communicate: they never call each other. Each agent is a graph node that reads the
shared `WorkflowState`, and returns a partial update that LangGraph merges back (lists marked
with a reducer, `events` and `errors`, are appended). Conditional edges inspect the state to
choose the next node. The workflow pauses BEFORE `decision_gate` so a human can approve/reject;
nothing is applied until a validated, approved decision is written into the state.

NOTE: node names must differ from state keys (LangGraph rule), hence the verb-style names in `N`.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from langgraph.graph import END, START, StateGraph

from agents.base_agent import BaseAgent
from agents.code_debugging_agent import CodeDebuggingAgent
from agents.data_quality_agent import DataQualityAgent
from agents.human_approval_agent import HumanApprovalAgent
from agents.log_investigation_agent import LogInvestigationAgent
from agents.pipeline_monitor_agent import PipelineMonitorAgent
from agents.post_execution_agent import PostExecutionAgent
from agents.rag_documentation_agent import RAGDocumentationAgent
from agents.root_cause_agent import RootCauseAgent
from agents.shared_state import FixStage, WorkflowState
from agents.validation_agent import ValidationAgent
from services.fix_service import FixApplier, FixApplyError

logger = logging.getLogger("workflow")


class N:
    """Node names. Must not collide with WorkflowState keys."""
    MONITOR, QUALITY, LOGS, DOCS = "monitor_pipeline", "check_data_quality", "investigate_logs", "retrieve_docs"
    ROOT_CAUSE, FIX, VALIDATE = "analyze_root_cause", "generate_fix", "validate_fix"
    REQUEST, GATE = "request_approval", "decision_gate"
    APPLY, RUN_NEXT, VERIFY = "apply_fix", "run_next_execution", "verify_execution"
    RETRY, ESCALATE, FINALIZE = "retry_fix", "escalate", "finalize"

    @classmethod
    def all(cls) -> list[str]:
        return [v for k, v in vars(cls).items() if k.isupper()]


@dataclass
class WorkflowAgents:
    monitor: PipelineMonitorAgent
    quality: DataQualityAgent
    logs: LogInvestigationAgent
    docs: RAGDocumentationAgent
    root_cause: RootCauseAgent
    debugger: CodeDebuggingAgent
    validator: ValidationAgent
    approval: HumanApprovalAgent
    post: PostExecutionAgent


PipelineRunner = Callable[[dict[str, Any]], Optional[dict[str, Any]]]
"""Observes/triggers the next pipeline run after a fix is applied. Returns
{'next_execution': {...}, 'artifacts_update': {...}} or None if no run is available yet."""


# ------------------------------- routing (pure functions) -------------------------------
def _failed(state: WorkflowState, agent: str) -> bool:
    return state.get("status") == f"error:{agent}"


def route_after_monitor(state: WorkflowState) -> str:
    if _failed(state, "pipeline_monitor"):
        return "escalate"
    return "investigate" if state.get("anomaly") else "healthy"


def route_after_root_cause(state: WorkflowState) -> str:
    return "escalate" if _failed(state, "root_cause") else "continue"


def route_after_debug(state: WorkflowState) -> str:
    return "validate" if state.get("fix") and state.get("status") == "fix_generated" else "escalate"


def route_after_validation(state: WorkflowState) -> str:
    if _failed(state, "validation"):
        return "escalate"
    if state.get("status") == "validated":
        return "approve"
    return "retry" if state.get("retry_count", 0) < state.get("max_retries", 2) else "escalate"


def route_after_request(state: WorkflowState) -> str:
    return "gate" if state.get("status") == "awaiting_approval" else "escalate"


def route_after_decision(state: WorkflowState) -> str:
    """Only a recorded human decision moves the workflow; anything else keeps it waiting."""
    return {"approved": "apply", "rejected": "finalize", "regenerate_requested": "regenerate",
            "revalidate": "revalidate", "escalated": "escalate"}.get(state.get("status", ""), "wait")


def route_after_apply(state: WorkflowState) -> str:
    return "next" if state.get("status") == "fix_applied" else "escalate"


def route_after_verify(state: WorkflowState) -> str:
    return "escalate" if _failed(state, "post_execution") else "finalize"


OUTCOMES = {"healthy": "healthy", "resolved": "resolved", "rejected": "rejected", "escalated": "escalated",
            "awaiting_post_execution": "awaiting_verification", "verification_failed": "verification_failed",
            "rolled_back": "rolled_back"}


# --------------------------------------- node helpers ---------------------------------------
def _event(state: WorkflowState, agent: str, status: str, message: str, sink: Optional[Callable], **data) -> dict:
    ev = {"agent": agent, "display_name": agent.replace("_", " ").title(), "status": status, "message": message,
          "workflow_id": state.get("workflow_id"), "incident_id": state.get("incident_id"),
          "tool_calls": 0, "tokens_in": 0, "tokens_out": 0, "retries": 0, "llm_used": False,
          "timestamp": datetime.now(timezone.utc).isoformat(), "duration_ms": None, "data": data}
    logger.info("[%s] %s: %s", agent, status, message)
    if sink:
        try:
            sink(ev)
        except Exception:  # noqa: BLE001
            logger.exception("event sink failed")
    return ev


def _escalation_reason(state: WorkflowState) -> str:
    parts = []
    if state.get("errors"):
        parts.append(state["errors"][-1])
    val = state.get("validation")
    if val and not val.get("passed"):
        failed = [c["name"] for c in val.get("checks", []) if not c["passed"] and c["critical"]]
        parts.append(f"last validation failed critical checks: {', '.join(failed)}" if failed else "validation did not pass")
    if state.get("retry_count", 0) >= state.get("max_retries", 2):
        parts.append("retry limit reached")
    return "; ".join(parts) or "Escalated for human review"


def build_workflow(agents: WorkflowAgents, *, applier: FixApplier, checkpointer: Any,
                   pipeline_runner: Optional[PipelineRunner] = None, memory: Any = None,
                   on_finish: Optional[Callable[[dict], None]] = None,
                   event_sink: Optional[Callable[[dict], None]] = None):
    """Assemble and compile the graph. The returned graph pauses before `decision_gate`."""
    assert not set(N.all()) & set(WorkflowState.__annotations__), "node name collides with a state key"

    def apply_fix(state: WorkflowState) -> dict:
        try:
            info = applier.apply(state["fix"], state.get("approval"))
        except (FixApplyError, KeyError, OSError) as exc:
            ev = _event(state, "apply_fix", "error", f"Fix NOT applied: {exc}", event_sink)
            return {"status": "error:apply_fix", "errors": [f"apply_fix: {exc}"], "events": [ev]}
        fix = {**state["fix"], "stage": FixStage.APPLIED.value, "backup_path": info["backup_path"]}
        ev = _event(state, "apply_fix", "success", f"Applied approved fix v{fix['version']} (backup created)", event_sink,
                    backup_path=info["backup_path"])
        return {"fix": fix, "fix_application": info, "status": "fix_applied", "events": [ev]}

    def run_next(state: WorkflowState) -> dict:
        if pipeline_runner is None:
            ev = _event(state, "run_next_execution", "info", "No pipeline runner configured; awaiting next execution", event_sink)
            return {"events": [ev]}
        try:
            res = pipeline_runner(dict(state)) or {}
        except Exception as exc:  # noqa: BLE001
            ev = _event(state, "run_next_execution", "error", f"Could not observe next execution: {exc}", event_sink)
            return {"errors": [f"run_next_execution: {exc}"], "events": [ev]}
        out: dict[str, Any] = {}
        if res.get("next_execution"):
            out["next_execution"] = res["next_execution"]
            out["artifacts"] = {**(state.get("artifacts") or {}), **(res.get("artifacts_update") or {})}
        msg = "Observed next pipeline execution" if out else "Next execution not available yet"
        out["events"] = [_event(state, "run_next_execution", "success" if out else "info", msg, event_sink)]
        return out

    def retry_fix(state: WorkflowState) -> dict:
        n = state.get("retry_count", 0) + 1
        ev = _event(state, "retry_fix", "info", f"Validation failed; regenerating fix (retry {n}/{state.get('max_retries', 2)})", event_sink)
        return {"retry_count": n, "events": [ev]}

    def escalate(state: WorkflowState) -> dict:
        reason = _escalation_reason(state)
        ev = _event(state, "escalate", "warning", f"Escalated to a human engineer: {reason}", event_sink)
        return {"status": "escalated", "escalation_reason": reason, "events": [ev]}

    def finalize(state: WorkflowState) -> dict:
        outcome = OUTCOMES.get(state.get("status", ""), "incomplete")
        update: dict[str, Any] = {"outcome": outcome}
        if memory is not None and state.get("root_cause") and outcome != "healthy":
            try:
                memory.record_from_state({**state, **update})
            except Exception:  # noqa: BLE001 - memory is best-effort
                logger.exception("incident memory update failed")
        update["events"] = [_event(state, "workflow", "success", f"Workflow finished: {outcome}", event_sink, outcome=outcome)]
        if on_finish:
            try:
                on_finish({**state, **update})
            except Exception:  # noqa: BLE001
                logger.exception("on_finish hook failed")
        return update

    g = StateGraph(WorkflowState)
    g.add_node(N.MONITOR, agents.monitor.run)
    g.add_node(N.QUALITY, agents.quality.run)
    g.add_node(N.LOGS, agents.logs.run)
    g.add_node(N.DOCS, agents.docs.run)
    g.add_node(N.ROOT_CAUSE, agents.root_cause.run)
    g.add_node(N.FIX, agents.debugger.run)
    g.add_node(N.VALIDATE, agents.validator.run)
    g.add_node(N.REQUEST, agents.approval.run)
    g.add_node(N.GATE, lambda state: {})  # pause point; the decision is written before resuming
    g.add_node(N.APPLY, apply_fix)
    g.add_node(N.RUN_NEXT, run_next)
    g.add_node(N.VERIFY, agents.post.run)
    g.add_node(N.RETRY, retry_fix)
    g.add_node(N.ESCALATE, escalate)
    g.add_node(N.FINALIZE, finalize)

    g.add_edge(START, N.MONITOR)
    g.add_conditional_edges(N.MONITOR, route_after_monitor,
                            {"investigate": N.QUALITY, "healthy": N.FINALIZE, "escalate": N.ESCALATE})
    g.add_edge(N.QUALITY, N.LOGS)
    g.add_edge(N.LOGS, N.DOCS)
    g.add_edge(N.DOCS, N.ROOT_CAUSE)
    g.add_conditional_edges(N.ROOT_CAUSE, route_after_root_cause, {"continue": N.FIX, "escalate": N.ESCALATE})
    g.add_conditional_edges(N.FIX, route_after_debug, {"validate": N.VALIDATE, "escalate": N.ESCALATE})
    g.add_conditional_edges(N.VALIDATE, route_after_validation,
                            {"approve": N.REQUEST, "retry": N.RETRY, "escalate": N.ESCALATE})
    g.add_edge(N.RETRY, N.FIX)
    g.add_conditional_edges(N.REQUEST, route_after_request, {"gate": N.GATE, "escalate": N.ESCALATE})
    g.add_conditional_edges(N.GATE, route_after_decision,
                            {"apply": N.APPLY, "finalize": N.FINALIZE, "regenerate": N.FIX, "revalidate": N.VALIDATE,
                             "escalate": N.ESCALATE, "wait": N.GATE})
    g.add_conditional_edges(N.APPLY, route_after_apply, {"next": N.RUN_NEXT, "escalate": N.ESCALATE})
    g.add_edge(N.RUN_NEXT, N.VERIFY)
    g.add_conditional_edges(N.VERIFY, route_after_verify, {"finalize": N.FINALIZE, "escalate": N.ESCALATE})
    g.add_edge(N.ESCALATE, N.FINALIZE)
    g.add_edge(N.FINALIZE, END)
    return g.compile(checkpointer=checkpointer, interrupt_before=[N.GATE])


def build_checkpointer(sqlite_path: Optional[str]) -> tuple[Any, str]:
    """SQLite checkpointer (survives restarts) if available, else in-memory. Returns (saver, kind)."""
    if sqlite_path:
        try:
            from langgraph.checkpoint.sqlite import SqliteSaver
            return SqliteSaver(sqlite3.connect(sqlite_path, check_same_thread=False)), "sqlite"
        except ImportError:
            logger.warning("langgraph-checkpoint-sqlite not installed: workflow state will NOT survive restarts")
    from langgraph.checkpoint.memory import MemorySaver
    return MemorySaver(), "memory"
