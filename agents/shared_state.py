"""Shared LangGraph state plus the Pydantic schemas each agent reads/writes.

Design: the graph state is a TypedDict of JSON-serialisable values so LangGraph can
checkpoint it. Each agent validates its slice with a Pydantic model, then stores
`model.model_dump(mode="json")` back into the state.
"""
from __future__ import annotations

import operator
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, Optional, TypedDict

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class FixStage(str, Enum):
    GENERATED = "generated"
    VALIDATED = "validated"
    APPROVED = "approved"
    APPLIED = "applied"
    VERIFIED = "verified"
    REJECTED = "rejected"
    ROLLED_BACK = "rolled_back"


# ----------------------------- agent output schemas -----------------------------

class AnomalyEvent(BaseModel):
    """Output of the Pipeline Monitoring Agent (deterministic)."""
    pipeline_id: str
    execution_id: str
    anomaly_type: str
    severity: Severity
    method: str
    expected_value: Optional[float] = None
    actual_value: Optional[float] = None
    deviation_pct: Optional[float] = None
    detected_at: datetime = Field(default_factory=utcnow)
    recommended_action: str = ""


class CheckResult(BaseModel):
    name: str
    passed: bool
    critical: bool = False
    detail: str = ""


class DataQualityReport(BaseModel):
    score: float = Field(ge=0, le=100)
    passed_checks: list[CheckResult] = []
    failed_checks: list[CheckResult] = []
    column_stats: dict[str, Any] = {}
    recommendations: list[str] = []
    row_loss: dict[str, Any] = {}


class LogFindings(BaseModel):
    error_category: str = "unknown"
    failed_task: Optional[str] = None
    error_message: str = ""
    relevant_traceback: str = ""
    failure_timestamp: Optional[datetime] = None
    probable_explanation: str = ""
    confidence: float = Field(default=0.0, ge=0, le=1)
    llm_used: bool = False


class RetrievedChunk(BaseModel):
    text: str
    source: str
    section: Optional[str] = None
    page: Optional[int] = None
    relevance: float = Field(ge=0, le=1)
    flagged: bool = False  # True if instruction-like content was redacted


class RAGEvidence(BaseModel):
    query: str
    chunks: list[RetrievedChunk] = []
    similar_incidents: list[dict[str, Any]] = []
    note: str = ""


class RootCauseFinding(BaseModel):
    root_cause: str
    confidence: float = Field(ge=0, le=1)
    confirmed_facts: list[str] = []   # observed directly in data/logs
    hypotheses: list[str] = []        # inferred, not yet proven
    supporting_evidence: list[str] = []
    alternatives: list[str] = []
    impact: str = ""
    category: str = "unknown"        # machine-readable cause tag, e.g. inner_join_row_loss
    details: dict[str, Any] = {}     # machine-readable evidence (e.g. join_table)


class FixProposal(BaseModel):
    target_file: str
    language: str
    original_code: str
    proposed_code: str
    explanation: str
    version: int = 1
    stage: FixStage = FixStage.GENERATED
    diff: str = ""
    confidence: float = 0.0
    what_if: dict[str, Any] = {}      # populated from real sandbox runs only
    edited_by_human: bool = False
    backup_path: Optional[str] = None


class ValidationReport(BaseModel):
    checks: list[CheckResult] = []
    before_metrics: dict[str, Any] = {}
    after_metrics: dict[str, Any] = {}
    passed: bool = False
    critical_failed: bool = True   # default-deny: must be proven False
    warnings: list[str] = []
    confidence_breakdown: dict[str, Any] = {}

    def recompute(self) -> "ValidationReport":
        self.critical_failed = any(c.critical and not c.passed for c in self.checks)
        self.passed = bool(self.checks) and not self.critical_failed
        return self


class ApprovalDecision(BaseModel):
    decision: str  # approve | reject | regenerate | manual_edit
    user_id: str
    reason: Optional[str] = None
    fix_version: int
    decided_at: datetime = Field(default_factory=utcnow)


class PostExecutionReport(BaseModel):
    execution_id: Optional[str] = None
    anomaly_resolved: bool = False
    new_problems: list[str] = []
    checks: list[CheckResult] = []
    summary: str = ""


# --------------------------------- graph state ----------------------------------

class WorkflowState(TypedDict, total=False):
    """State passed between LangGraph nodes. Lists with a reducer are appended to."""
    workflow_id: str
    incident_id: str
    pipeline_id: str
    execution_id: str

    # inputs supplied by the pipeline layer
    execution: dict[str, Any]          # status, records_out, duration_seconds, quality_score, logs...
    history: list[dict[str, Any]]      # prior executions, oldest -> newest
    thresholds: dict[str, Any]         # per-pipeline overrides
    artifacts: dict[str, Any]          # file paths: source_csv, output_csv, sql_file, tables{}...
    quality_rules: list[dict[str, Any]]
    next_execution: dict[str, Any]     # observed run after a fix was applied

    anomaly: Optional[dict[str, Any]]
    anomalies: list[dict[str, Any]]
    approval_request: Optional[dict[str, Any]]
    fix_application: Optional[dict[str, Any]]
    outcome: str                       # healthy|resolved|rejected|escalated|awaiting_verification|verification_failed|rolled_back
    escalation_reason: str
    data_quality: Optional[dict[str, Any]]
    log_findings: Optional[dict[str, Any]]
    rag_evidence: Optional[dict[str, Any]]
    root_cause: Optional[dict[str, Any]]
    fix: Optional[dict[str, Any]]
    validation: Optional[dict[str, Any]]
    approval: Optional[dict[str, Any]]
    post_execution: Optional[dict[str, Any]]

    retry_count: int
    max_retries: int
    status: str
    errors: Annotated[list[str], operator.add]
    events: Annotated[list[dict[str, Any]], operator.add]  # audit trail of agent steps


def new_state(pipeline_id: str, execution_id: str, incident_id: str,
              workflow_id: str, max_retries: int = 2) -> WorkflowState:
    """Build the initial state for a workflow run."""
    return WorkflowState(
        workflow_id=workflow_id, incident_id=incident_id,
        pipeline_id=pipeline_id, execution_id=execution_id,
        retry_count=0, max_retries=max_retries, status="started",
        errors=[], events=[],
    )
