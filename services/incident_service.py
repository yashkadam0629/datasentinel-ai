"""Incident persistence and lifecycle.

The LangGraph checkpoint holds the live workflow state; this service mirrors every important result
into the relational database (incidents, anomalies, root cause, fixes, validations, approvals, agent
logs, post-execution verification, notifications) so it survives restarts and powers the API/UI.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agents.shared_state import ApprovalDecision
from backend.container import Container
from database.models import (AgentExecutionLog, Anomaly, ApprovalHistory, GeneratedFix, Incident, Notification, Pipeline,
                             PipelineExecution, PostExecutionVerification, RootCauseReport, User, ValidationResult)
from pipelines.customer_pipeline import run_customer_pipeline
from pipelines.data_import import ImportResult
from pipelines.data_runner import PIPELINE_NAME, REAL_THRESHOLDS
from pipelines.demo_data import write_demo_data
from pipelines.pipeline_simulator import SIM_THRESHOLDS
from pipelines.scenarios import SCENARIOS
from services.pipeline_service import PipelineError, iso
from services.workflow_service import WorkflowNotFound, WorkflowStateError  # noqa: F401  (re-exported)

logger = logging.getLogger("audit.incident")
ACTIVE_FIX_STAGES = {"generated", "validated", "approved"}
INVESTIGATABLE = {"detected", "investigating", "escalated"}


class IncidentConflict(Exception):
    """The action is not valid for the incident's current state (maps to HTTP 409)."""


def _parse(ts: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(ts) if ts else None


def incident_status(snap: dict[str, Any]) -> str:
    """Map a workflow snapshot to the incident status shown to users. 'resolved' only after verification."""
    st = snap["state"]
    stage = (st.get("fix") or {}).get("stage")
    outcome = st.get("outcome")
    if snap["awaiting_decision"]:
        return "awaiting_approval"
    if outcome == "resolved" and stage == "verified":
        return "resolved"
    if outcome in ("rolled_back", "rejected", "verification_failed", "escalated"):
        return outcome
    if outcome == "awaiting_verification" or stage == "applied":
        return "fix_applied"
    return "investigating"


class IncidentService:
    def __init__(self, db: Session, c: Container) -> None:
        self.db, self.c = db, c
        self._new_notifications: list[Notification] = []

    # ------------------------------------------------------------------ executions
    def save_execution(self, pipeline_id: str, ex: dict[str, Any]) -> PipelineExecution:
        row = self.db.get(PipelineExecution, ex["id"])
        if row is None:
            row = PipelineExecution(id=ex["id"], pipeline_id=pipeline_id)
            self.db.add(row)
        row.run_source = ex.get("run_source", "simulator")
        row.scenario, row.status = ex.get("scenario"), ex.get("status", "unknown")
        row.records_in, row.records_out = ex.get("records_in"), ex.get("records_out")
        row.duration_seconds, row.quality_score = ex.get("duration_seconds"), ex.get("quality_score")
        row.logs = ex.get("logs", "")
        row.extra = {"label": ex.get("label"), "failed_task": ex.get("failed_task")}
        row.started_at = _parse(ex.get("started_at")) or row.started_at or datetime.now(timezone.utc)
        row.finished_at = _parse(ex.get("finished_at"))
        self.db.flush()
        return row

    def _ensure_baseline(self, pipeline: Pipeline) -> None:
        """Persist the simulator's (really executed) baseline runs once, so charts have history."""
        has = self.db.scalar(select(func.count()).select_from(PipelineExecution).where(
            PipelineExecution.pipeline_id == pipeline.id, PipelineExecution.scenario == "baseline"))
        if not has:
            for ex in self.c.simulator.history():
                self.save_execution(pipeline.id, ex)
            self.db.commit()

    # ------------------------------------------------------------------ running pipelines
    def run_pipeline(self, pipeline: Pipeline, scenario: str) -> dict[str, Any]:
        runner = (pipeline.config or {}).get("runner")
        if runner == "sales_simulator":
            return self._run_sales(pipeline, scenario)
        if runner == "customer_simulator":
            if scenario != "normal":
                raise PipelineError("The customer pipeline only supports the 'normal' run")
            return self._run_customer(pipeline)
        raise PipelineError(f"Pipeline '{pipeline.name}' has no runnable implementation here. "
                            "Register it with Airflow (airflow_dag_id) and monitor its runs instead.")

    # ------------------------------------------------------------------ real (uploaded) data
    def uploaded_pipeline(self) -> Pipeline:
        """The pipeline that monitors user-uploaded data (created on first use)."""
        p = self.db.scalar(select(Pipeline).where(Pipeline.name == PIPELINE_NAME))
        if p is None:
            p = Pipeline(id=str(uuid.uuid4()), name=PIPELINE_NAME, run_source="uploaded_data", is_demo=False,
                         description="Sales pipeline run on real data you upload (not synthetic, not Airflow).",
                         source="Uploaded CSV", destination="Local output file", config={"runner": None, "uploaded": True},
                         thresholds={})
            self.db.add(p)
            self.db.commit()
        return p

    def run_uploaded(self, imported: ImportResult, filename: str) -> dict[str, Any]:
        """Run the real pipeline on uploaded data, then monitor it with the agent workflow."""
        pipeline = self.uploaded_pipeline()
        with self.c.run_lock:
            prior = self.db.scalars(select(PipelineExecution).where(
                PipelineExecution.pipeline_id == pipeline.id, PipelineExecution.run_source == "uploaded_data",
                PipelineExecution.scenario == "uploaded").order_by(PipelineExecution.started_at)).all()
            history = [{"status": e.status, "records_in": e.records_in, "records_out": e.records_out,
                        "duration_seconds": e.duration_seconds, "quality_score": e.quality_score,
                        "started_at": iso(e.started_at)} for e in prior]
            run = self.c.data_runner.run(imported, filename=filename)
            thresholds = {**REAL_THRESHOLDS, **(pipeline.thresholds or {})}
            self.save_execution(pipeline.id, run.execution)
            self.db.commit()
            incident_id = str(uuid.uuid4())
            snap = self.c.workflow.start(
                pipeline_id=pipeline.id, execution_id=run.execution["id"], execution=run.execution, history=history,
                artifacts=run.artifacts, quality_rules=run.quality_rules, thresholds=thresholds, incident_id=incident_id)
        incident = None
        if snap["state"].get("anomaly") or snap["state"].get("errors"):
            incident = self.sync(snap, pipeline.id, run.execution["id"])
        return {"pipeline": PIPELINE_NAME, "execution": run.execution | {"logs": "(see execution logs endpoint)"},
                "outcome": snap["outcome"] if not snap["awaiting_decision"] else "awaiting_approval",
                "incident_id": incident.id if incident else None, "import_notes": run.notes,
                "history_runs": len(history)}

    def _run_sales(self, pipeline: Pipeline, scenario: str) -> dict[str, Any]:
        if scenario not in SCENARIOS:
            raise PipelineError(f"Unknown scenario '{scenario}'. Available: {sorted(SCENARIOS)}")
        with self.c.run_lock:
            self._ensure_baseline(pipeline)
            run = self.c.simulator.run_scenario(scenario)
            thresholds = {**SIM_THRESHOLDS, **(pipeline.thresholds or {})}
            self.save_execution(pipeline.id, run.execution)
            self.db.commit()
            incident_id = str(uuid.uuid4())
            snap = self.c.workflow.start(
                pipeline_id=pipeline.id, execution_id=run.execution["id"], execution=run.execution, history=run.history,
                artifacts=run.artifacts, quality_rules=run.quality_rules, thresholds=thresholds, incident_id=incident_id)
        incident = None
        if snap["state"].get("anomaly") or snap["state"].get("errors"):
            incident = self.sync(snap, pipeline.id, run.execution["id"])
        return {"scenario": SCENARIOS[scenario].to_dict(), "execution": run.execution | {"logs": "(see execution logs endpoint)"},
                "outcome": snap["outcome"] if not snap["awaiting_decision"] else "awaiting_approval",
                "incident_id": incident.id if incident else None}

    def _run_customer(self, pipeline: Pipeline) -> dict[str, Any]:
        demo = self.c.simulator.data_dir / "demo"
        if not (demo / "customers.csv").exists():
            write_demo_data(demo, n_sales=self.c.settings.sim_n_sales, seed=42)
        started = datetime.now(timezone.utc)
        res = run_customer_pipeline(demo / "customers.csv", self.c.simulator.data_dir / "runs" / "customers_clean.csv")
        ex = {"id": str(uuid.uuid4()), "run_source": "simulator", "label": "SIMULATED demo run (synthetic data, not Airflow)",
              "scenario": "normal", "status": res.status, "records_in": res.stats["rows_in"], "records_out": res.records_out,
              "duration_seconds": res.duration_seconds, "quality_score": None,
              "logs": f"[SIMULATOR] customer pipeline run. stats={res.stats}", "started_at": started.isoformat(),
              "finished_at": datetime.now(timezone.utc).isoformat()}
        self.save_execution(pipeline.id, ex)
        self.db.commit()
        return {"execution": ex | {"logs": ex["logs"]}, "outcome": "healthy", "incident_id": None, "scenario": None}

    # ------------------------------------------------------------------ persistence sync
    def sync(self, snap: dict[str, Any], pipeline_id: Optional[str] = None, execution_id: Optional[str] = None) -> Incident:
        """Mirror a workflow snapshot into the database (idempotent)."""
        st, db = snap["state"], self.db
        iid = st["incident_id"]
        inc = db.get(Incident, iid)
        anomaly = st.get("anomaly") or {}
        status = incident_status(snap)
        is_new = inc is None
        if is_new:
            inc = Incident(id=iid, pipeline_id=pipeline_id or st["pipeline_id"], execution_id=execution_id or st.get("execution_id"),
                           title="", problem_type="unknown")
            db.add(inc)
        pipe = db.get(Pipeline, inc.pipeline_id)
        problem = anomaly.get("anomaly_type") or inc.problem_type
        dev = anomaly.get("deviation_pct")
        inc.workflow_id, inc.status, inc.problem_type = snap["workflow_id"], status, problem
        inc.severity = anomaly.get("severity") or inc.severity or "medium"
        inc.title = f"{pipe.name}: {problem.replace('_', ' ')}" + (f" ({dev:+.1f}%)" if dev is not None else "")
        rc = st.get("root_cause") or {}
        inc.root_cause_summary = rc.get("root_cause") or inc.root_cause_summary
        inc.evidence = {"anomalies": st.get("anomalies"), "log_findings": st.get("log_findings"),
                        "data_quality": st.get("data_quality"), "rag_evidence": st.get("rag_evidence"),
                        "escalation_reason": st.get("escalation_reason"), "errors": st.get("errors"),
                        "execution_summary": {k: (st.get("execution") or {}).get(k) for k in
                                              ("status", "records_in", "records_out", "duration_seconds", "quality_score",
                                               "run_source", "scenario", "failed_task")}}
        if status == "resolved" and inc.resolved_at is None:
            inc.resolved_at = datetime.now(timezone.utc)
        db.flush()
        if not db.scalar(select(func.count()).select_from(Anomaly).where(Anomaly.incident_id == iid)):
            for a in st.get("anomalies") or []:
                db.add(Anomaly(incident_id=iid, anomaly_type=a["anomaly_type"], severity=a["severity"], method=a["method"],
                               expected_value=a.get("expected_value"), actual_value=a.get("actual_value"),
                               deviation_pct=a.get("deviation_pct"), recommended_action=a.get("recommended_action", ""),
                               detected_at=_parse(a.get("detected_at")) or datetime.now(timezone.utc)))
        if rc:
            self._sync_root_cause(iid, rc)
        fix_row = self._sync_fix(iid, snap["workflow_id"], st) if st.get("fix") else None
        if fix_row and st.get("validation"):
            self._sync_validation(fix_row, st["validation"])
        nxt = st.get("next_execution")
        if nxt:
            self.save_execution(inc.pipeline_id, nxt)
        if fix_row and st.get("post_execution"):
            self._sync_post(fix_row, st["post_execution"], nxt)
        self._sync_logs(iid, snap["workflow_id"], st.get("events") or [])
        self._notify(inc, snap, fix_row, is_new)
        db.commit()
        if self._new_notifications:   # external channels only after the data is safely committed
            fresh, self._new_notifications = self._new_notifications, []
            self.c.notifier.dispatch(fresh)
        return inc

    def _sync_root_cause(self, iid: str, rc: dict) -> None:
        row = self.db.scalar(select(RootCauseReport).where(RootCauseReport.incident_id == iid)) or RootCauseReport(incident_id=iid, root_cause="")
        row.root_cause, row.confidence = rc["root_cause"], rc["confidence"]
        row.confirmed_facts, row.hypotheses, row.alternatives, row.impact = (
            rc.get("confirmed_facts", []), rc.get("hypotheses", []), rc.get("alternatives", []), rc.get("impact", ""))
        row.evidence = {"supporting_evidence": rc.get("supporting_evidence", []), "category": rc.get("category"),
                        "details": rc.get("details", {})}
        self.db.add(row)

    def _sync_fix(self, iid: str, workflow_id: str, st: dict) -> GeneratedFix:
        f = st["fix"]
        row = self.db.scalar(select(GeneratedFix).where(GeneratedFix.incident_id == iid, GeneratedFix.workflow_id == workflow_id,
                                                        GeneratedFix.version == f["version"]))
        if row is None:
            for old in self.db.scalars(select(GeneratedFix).where(GeneratedFix.incident_id == iid)):
                if old.stage in ACTIVE_FIX_STAGES:
                    old.stage = "superseded"
            row = GeneratedFix(incident_id=iid, workflow_id=workflow_id, version=f["version"])
            self.db.add(row)
        row.stage, row.target_file, row.language = f["stage"], f["target_file"], f["language"]
        row.original_code, row.proposed_code, row.diff, row.explanation = (
            f["original_code"], f["proposed_code"], f.get("diff", ""), f.get("explanation", ""))
        row.what_if, row.confidence = f.get("what_if") or {}, f.get("confidence") or 0.0
        row.backup_path, row.edited_by_human = f.get("backup_path"), bool(f.get("edited_by_human"))
        self.db.flush()
        return row

    def _sync_validation(self, fix: GeneratedFix, v: dict) -> None:
        row = self.db.scalar(select(ValidationResult).where(ValidationResult.fix_id == fix.id)) or ValidationResult(fix_id=fix.id)
        row.passed, row.critical_failed, row.checks = v["passed"], v["critical_failed"], v.get("checks", [])
        row.warnings, row.confidence_breakdown = v.get("warnings", []), v.get("confidence_breakdown", {})
        row.before_metrics, row.after_metrics = v.get("before_metrics", {}), v.get("after_metrics", {})
        self.db.add(row)

    def _sync_post(self, fix: GeneratedFix, post: dict, nxt: Optional[dict]) -> None:
        row = self.db.scalar(select(PostExecutionVerification).where(PostExecutionVerification.fix_id == fix.id)) \
            or PostExecutionVerification(fix_id=fix.id)
        row.execution_id = (nxt or {}).get("id")
        row.anomaly_resolved, row.new_problems = post["anomaly_resolved"], post.get("new_problems", [])
        row.checks, row.report = post.get("checks", []), {"summary": post.get("summary", "")}
        self.db.add(row)

    def _sync_logs(self, iid: str, workflow_id: str, events: list[dict]) -> None:
        have = self.db.scalar(select(func.count()).select_from(AgentExecutionLog).where(AgentExecutionLog.workflow_id == workflow_id)) or 0
        for ev in events[have:]:  # events are append-only, so index = identity
            self.db.add(AgentExecutionLog(
                incident_id=iid, workflow_id=workflow_id, agent_name=ev["agent"], status=ev["status"], message=ev["message"],
                duration_ms=ev.get("duration_ms"), tokens_in=ev.get("tokens_in", 0), tokens_out=ev.get("tokens_out", 0),
                tool_calls=ev.get("tool_calls", 0), retries=ev.get("retries", 0), api_errors=ev.get("api_errors", 0),
                error=ev["message"] if ev["status"] == "error" else None, output=ev.get("data") or {},
                created_at=_parse(ev.get("timestamp")) or datetime.now(timezone.utc)))

    def _notify(self, inc: Incident, snap: dict, fix: Optional[GeneratedFix], is_new: bool) -> None:
        def add(kind: str, title: str, body: str) -> None:
            if not self.db.scalar(select(Notification).where(Notification.incident_id == inc.id, Notification.kind == kind,
                                                             Notification.title == title)):
                n = Notification(kind=kind, title=title, body=body, incident_id=inc.id)
                self.db.add(n)
                self._new_notifications.append(n)
        if is_new and inc.severity in ("high", "critical"):
            add("critical_incident", f"{inc.severity.title()} incident: {inc.title}", inc.root_cause_summary or "Investigation started")
        val = snap["state"].get("validation")
        if fix and val and not val["passed"]:
            failed = [c["name"] for c in val.get("checks", []) if not c["passed"] and c["critical"]]
            add("validation_failed", f"Validation failed for fix v{fix.version} ({inc.title})", ", ".join(failed))
        if snap["awaiting_decision"] and fix:
            add("pending_approval", f"Fix v{fix.version} awaits approval ({inc.title})", "Review the diff and validation results.")
        if inc.status == "resolved":
            add("resolved", f"Resolved and verified: {inc.title}", "The next execution confirmed the fix.")

    # ------------------------------------------------------------------ lifecycle actions
    def _snapshot(self, inc: Incident) -> dict[str, Any]:
        if not inc.workflow_id:
            raise IncidentConflict("Incident has no workflow")
        try:
            return self.c.workflow.get(inc.workflow_id)
        except WorkflowNotFound as exc:
            raise IncidentConflict("Workflow state is no longer available (checkpoint missing)") from exc

    def fix_for(self, fix_id: str) -> tuple[GeneratedFix, Incident]:
        fix = self.db.get(GeneratedFix, fix_id)
        inc = self.db.get(Incident, fix.incident_id) if fix else None
        if not fix or not inc:
            raise LookupError("Fix not found")
        return fix, inc

    def _require_current(self, fix: GeneratedFix, inc: Incident, snap: dict) -> None:
        cur = snap["state"].get("fix") or {}
        if fix.workflow_id != inc.workflow_id or fix.version != cur.get("version"):
            raise IncidentConflict(f"Fix v{fix.version} is no longer the current proposal (current: v{cur.get('version')})")

    def decide(self, fix_id: str, user: User, decision: str, reason: Optional[str] = None,
               edited_code: Optional[str] = None, fix_version: Optional[int] = None) -> Incident:
        fix, inc = self.fix_for(fix_id)
        snap = self._snapshot(inc)
        self._require_current(fix, inc, snap)
        if fix_version is not None and fix_version != fix.version:
            raise IncidentConflict(f"Stale decision: fix is v{fix.version}, request was for v{fix_version}")
        validation = snap["state"].get("validation") or {}
        d = ApprovalDecision(decision=decision, user_id=user.id, reason=reason, fix_version=fix.version)
        new_snap = self.c.workflow.decide(inc.workflow_id, d, user.role, edited_code)  # raises ApprovalError & co.
        self.db.add(ApprovalHistory(fix_id=fix.id, user_id=user.id, decision=decision, reason=reason, fix_version=fix.version,
                                    validation_snapshot={"passed": validation.get("passed"), "checks": validation.get("checks", []),
                                                         "confidence": fix.confidence}))
        logger.info("DECISION %s on fix %s v%s by user %s (%s)", decision, fix.id, fix.version, user.id, user.role)
        return self.sync(new_snap)

    def revalidate(self, fix_id: str) -> Incident:
        fix, inc = self.fix_for(fix_id)
        self._require_current(fix, inc, self._snapshot(inc))
        return self.sync(self.c.workflow.revalidate(inc.workflow_id))

    def verify(self, incident: Incident) -> Incident:
        """Observe a real subsequent execution (simulator re-run with current deployed SQL) and verify the applied fix."""
        snap = self._snapshot(incident)
        if (snap["state"].get("fix") or {}).get("stage") != "applied":
            raise IncidentConflict("Only an applied, unverified fix can be verified")
        with self.c.run_lock:
            res = self.c.simulator.rerun(snap["state"]["artifacts"], snap["state"]["execution"])
            new_snap = self.c.workflow.verify(incident.workflow_id, res["next_execution"], res.get("artifacts_update"))
        return self.sync(new_snap)

    def rollback(self, incident: Incident, user: User) -> Incident:
        snap = self._snapshot(incident)
        try:
            new_snap = self.c.workflow.rollback(incident.workflow_id, user.id, user.role)
        except WorkflowStateError as exc:
            raise IncidentConflict(str(exc)) from exc
        logger.info("ROLLBACK incident %s by user %s", incident.id, user.id)
        return self.sync(new_snap)

    def investigate(self, incident: Incident) -> Incident:
        """Re-run the investigation workflow (e.g. after uploading documentation or fixing configuration)."""
        if incident.status not in INVESTIGATABLE:
            raise IncidentConflict(f"Incident is '{incident.status}'; only escalated/unresolved incidents can be re-investigated")
        st = self._snapshot(incident)["state"]
        with self.c.run_lock:
            snap = self.c.workflow.start(
                pipeline_id=incident.pipeline_id, execution_id=st["execution_id"], execution=st["execution"],
                history=st.get("history", []), artifacts=st["artifacts"], quality_rules=st.get("quality_rules"),
                thresholds=st.get("thresholds"), incident_id=incident.id)
        return self.sync(snap)
