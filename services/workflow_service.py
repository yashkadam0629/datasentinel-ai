"""WorkflowRunner: the application-facing API over the LangGraph workflow.

start -> (pauses for approval) -> decide -> (applies, observes next run) -> verify / rollback.
Each workflow has a workflow_id (also the LangGraph thread_id) and an incident_id.
"""
from __future__ import annotations

import logging
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from agents.code_debugging_agent import CodeDebuggingAgent
from agents.data_quality_agent import DataQualityAgent
from agents.human_approval_agent import ALLOWED_ROLES, ApprovalNotAllowed, HumanApprovalAgent
from agents.log_investigation_agent import LogInvestigationAgent
from agents.pipeline_monitor_agent import PipelineMonitorAgent
from agents.post_execution_agent import PostExecutionAgent
from agents.rag_documentation_agent import RAGDocumentationAgent
from agents.root_cause_agent import RootCauseAgent
from agents.shared_state import ApprovalDecision, FixStage, new_state
from agents.validation_agent import ValidationAgent
from agents.workflow_graph import N, WorkflowAgents, build_checkpointer, build_workflow
from services.fix_service import FixApplier, FixApplyError

logger = logging.getLogger(__name__)


class WorkflowNotFound(Exception):
    pass


class WorkflowStateError(Exception):
    """The requested action is not valid for the workflow's current state."""


class WorkflowRunner:
    def __init__(self, *, llm: Any = None, kb: Any = None, default_thresholds: Optional[dict] = None,
                 max_retries: int = 2, applier: Optional[FixApplier] = None,
                 pipeline_runner: Optional[Callable] = None, checkpointer: Any = None,
                 checkpoint_path: Optional[str] = None, event_sink: Optional[Callable] = None,
                 approved_roots: Optional[list[Path]] = None, recursion_limit: int = 50,
                 on_finish: Optional[Callable] = None) -> None:
        if checkpointer is not None:
            self.checkpointer, self.checkpointer_kind = checkpointer, "custom"
        else:
            self.checkpointer, self.checkpointer_kind = build_checkpointer(checkpoint_path)
        self.max_retries, self.recursion_limit = max_retries, recursion_limit
        self.memory = kb.memory if kb else None
        self.applier = applier or FixApplier()
        common = {"event_sink": event_sink}
        self.agents = WorkflowAgents(
            monitor=PipelineMonitorAgent(default_thresholds=default_thresholds, **common),
            quality=DataQualityAgent(**common),
            logs=LogInvestigationAgent(llm=llm, **common),
            docs=RAGDocumentationAgent(retriever=kb.retriever if kb else None, memory=kb.memory if kb else None,
                                       min_relevance=kb.min_relevance if kb else 0.25, **common),
            root_cause=RootCauseAgent(llm=llm, **common),
            debugger=CodeDebuggingAgent(approved_roots=approved_roots, llm=llm, **common),
            validator=ValidationAgent(**common),
            approval=HumanApprovalAgent(**common),
            post=PostExecutionAgent(default_thresholds=default_thresholds, **common))
        self.event_sink = event_sink
        self.graph = build_workflow(self.agents, applier=self.applier, checkpointer=self.checkpointer,
                                    pipeline_runner=pipeline_runner, memory=kb.memory if kb else None,
                                    on_finish=on_finish, event_sink=event_sink)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)

    # ------------------------------------------------------------------ public API
    def start(self, *, pipeline_id: str, execution_id: str, execution: dict, history: list[dict],
              artifacts: dict, quality_rules: Optional[list[dict]] = None, thresholds: Optional[dict] = None,
              incident_id: Optional[str] = None) -> dict[str, Any]:
        """Run the workflow until it finishes or pauses for human approval."""
        workflow_id = str(uuid.uuid4())
        state = new_state(pipeline_id, execution_id, incident_id or str(uuid.uuid4()), workflow_id, self.max_retries)
        state.update(execution=execution, history=history, artifacts=artifacts,
                     quality_rules=quality_rules or [], thresholds=thresholds or {})
        with self._locks[workflow_id]:
            self.graph.invoke(state, self._cfg(workflow_id))
        return self.get(workflow_id)

    def get(self, workflow_id: str) -> dict[str, Any]:
        snap = self.graph.get_state(self._cfg(workflow_id))
        if not snap.values:
            raise WorkflowNotFound(workflow_id)
        values = dict(snap.values)
        nxt = list(snap.next)
        return {"workflow_id": workflow_id, "incident_id": values.get("incident_id"),
                "status": values.get("status"), "outcome": values.get("outcome"),
                "awaiting_decision": N.GATE in nxt, "next": nxt, "state": values}

    def decide(self, workflow_id: str, decision: ApprovalDecision, user_role: str,
               edited_code: Optional[str] = None) -> dict[str, Any]:
        """Record a human decision and resume. Raises ApprovalError/ApprovalNotAllowed on rule violations."""
        with self._locks[workflow_id]:
            snap = self.get(workflow_id)
            if not snap["awaiting_decision"]:
                raise WorkflowStateError("Workflow is not waiting for a decision")
            update = self.agents.approval.apply_decision(snap["state"], decision, user_role, edited_code)
            cfg = self._cfg(workflow_id)
            # Record the decision AS the gate's output so the gate's own routing (apply/reject/regenerate/...) runs next.
            self.graph.update_state(cfg, update, as_node=N.GATE)
            self.graph.invoke(None, cfg)
        return self.get(workflow_id)

    def revalidate(self, workflow_id: str) -> dict[str, Any]:
        """Re-run validation on the fix awaiting approval (e.g. after documentation or rules changed)."""
        with self._locks[workflow_id]:
            snap = self.get(workflow_id)
            if not snap["awaiting_decision"]:
                raise WorkflowStateError("Only a fix awaiting approval can be re-validated")
            update = self.agents.validator.run(snap["state"])
            cfg = self._cfg(workflow_id)
            self.graph.update_state(cfg, update, as_node=N.VALIDATE)
            self.graph.invoke(None, cfg)
        return self.get(workflow_id)

    def verify(self, workflow_id: str, next_execution: dict, artifacts_update: Optional[dict] = None) -> dict[str, Any]:
        """Verify an applied fix against a later real execution (when none was available at apply time)."""
        with self._locks[workflow_id]:
            snap = self.get(workflow_id)
            st = snap["state"]
            if (st.get("fix") or {}).get("stage") != FixStage.APPLIED.value:
                raise WorkflowStateError("Only an applied, unverified fix can be verified")
            st = {**st, "next_execution": next_execution,
                  "artifacts": {**(st.get("artifacts") or {}), **(artifacts_update or {})}}
            update = self.agents.post.run(st)
            update.update(next_execution=next_execution, artifacts=st["artifacts"])
            cfg = self._cfg(workflow_id)
            self.graph.update_state(cfg, update, as_node=N.VERIFY)
            self.graph.invoke(None, cfg)
        return self.get(workflow_id)

    def rollback(self, workflow_id: str, user_id: str, user_role: str) -> dict[str, Any]:
        """Restore the pre-fix file from backup. Allowed only for applied fixes and authorised roles."""
        if user_role not in ALLOWED_ROLES:
            raise ApprovalNotAllowed(f"Role '{user_role}' may not roll back fixes")
        with self._locks[workflow_id]:
            st = self.get(workflow_id)["state"]
            fix, info = dict(st.get("fix") or {}), st.get("fix_application") or {}
            if fix.get("stage") not in (FixStage.APPLIED.value, FixStage.VERIFIED.value) or not info:
                raise WorkflowStateError("No applied fix to roll back")
            self.applier.rollback(info["backup_path"], info["target_file"])
            fix["stage"] = FixStage.ROLLED_BACK.value
            ev = {"agent": "rollback", "display_name": "Rollback", "status": "success",
                  "message": f"Fix v{fix['version']} rolled back by {user_id}; original file restored",
                  "workflow_id": workflow_id, "incident_id": st.get("incident_id"), "tool_calls": 0, "tokens_in": 0,
                  "tokens_out": 0, "retries": 0, "llm_used": False, "duration_ms": None, "data": {},
                  "timestamp": datetime.now(timezone.utc).isoformat()}
            if self.event_sink:
                self.event_sink(ev)
            self.graph.update_state(self._cfg(workflow_id),
                                    {"fix": fix, "status": "rolled_back", "outcome": "rolled_back", "events": [ev]},
                                    as_node=N.FINALIZE)
            if self.memory is not None:   # a rolled-back fix must stop being offered as a proven solution
                try:
                    self.memory.record_from_state({**st, "fix": fix})
                except Exception:  # noqa: BLE001 - memory is best-effort
                    logger.exception("incident memory update after rollback failed")
        return self.get(workflow_id)

    def _cfg(self, workflow_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": workflow_id}, "recursion_limit": self.recursion_limit}
