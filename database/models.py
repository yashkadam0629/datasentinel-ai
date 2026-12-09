"""ORM models. Persisted incident data survives restarts."""
from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Role(str, enum.Enum):
    ADMIN = "admin"
    ENGINEER = "engineer"
    VIEWER = "viewer"


class Severity(str, enum.Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentStatus(str, enum.Enum):
    DETECTED = "detected"
    INVESTIGATING = "investigating"
    FIX_GENERATED = "fix_generated"
    FIX_VALIDATED = "fix_validated"
    AWAITING_APPROVAL = "awaiting_approval"
    FIX_APPROVED = "fix_approved"
    FIX_APPLIED = "fix_applied"
    RESOLVED = "resolved"  # only after post-execution verification
    REJECTED = "rejected"
    ESCALATED = "escalated"
    VERIFICATION_FAILED = "verification_failed"
    ROLLED_BACK = "rolled_back"


class FixStage(str, enum.Enum):
    """Fix lifecycle. 'Resolved' is never claimed before VERIFIED."""
    GENERATED = "generated"
    VALIDATED = "validated"
    APPROVED = "approved"
    APPLIED = "applied"
    VERIFIED = "verified"
    REJECTED = "rejected"
    ROLLED_BACK = "rolled_back"
    SUPERSEDED = "superseded"


class RunSource(str, enum.Enum):
    AIRFLOW = "airflow"
    SIMULATOR = "simulator"
    UPLOADED = "uploaded_data"   # real data supplied by a user (never synthetic, never Airflow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(255), default="")
    hashed_password: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default=Role.ENGINEER.value)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Pipeline(Base):
    __tablename__ = "pipelines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(255), default="")
    destination: Mapped[str] = mapped_column(String(255), default="")
    run_source: Mapped[str] = mapped_column(String(20), default=RunSource.SIMULATOR.value)
    airflow_dag_id: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    thresholds: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # per-pipeline overrides
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    executions: Mapped[list["PipelineExecution"]] = relationship(back_populates="pipeline")
    incidents: Mapped[list["Incident"]] = relationship(back_populates="pipeline")


class PipelineDependency(Base):
    """Edge in the pipeline dependency graph: downstream depends on upstream."""
    __tablename__ = "pipeline_dependencies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    upstream_id: Mapped[str] = mapped_column(ForeignKey("pipelines.id"))
    downstream_id: Mapped[str] = mapped_column(ForeignKey("pipelines.id"))


class PipelineExecution(Base):
    __tablename__ = "pipeline_executions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    pipeline_id: Mapped[str] = mapped_column(ForeignKey("pipelines.id"), index=True)
    run_source: Mapped[str] = mapped_column(String(20))  # airflow | simulator (never mislabelled)
    scenario: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="running")
    records_in: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    records_out: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    quality_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    logs: Mapped[str] = mapped_column(Text, default="")
    extra: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    pipeline: Mapped[Pipeline] = relationship(back_populates="executions")


class Incident(Base):
    __tablename__ = "incidents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    pipeline_id: Mapped[str] = mapped_column(ForeignKey("pipelines.id"), index=True)
    execution_id: Mapped[Optional[str]] = mapped_column(ForeignKey("pipeline_executions.id"))
    workflow_id: Mapped[Optional[str]] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(255))
    severity: Mapped[str] = mapped_column(String(20), default=Severity.MEDIUM.value, index=True)
    problem_type: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(30), default=IncidentStatus.DETECTED.value, index=True)
    root_cause_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # log findings, data quality, RAG evidence, approval request

    pipeline: Mapped[Pipeline] = relationship(back_populates="incidents")
    anomalies: Mapped[list["Anomaly"]] = relationship(back_populates="incident")
    fixes: Mapped[list["GeneratedFix"]] = relationship(back_populates="incident")


class Anomaly(Base):
    __tablename__ = "anomalies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    anomaly_type: Mapped[str] = mapped_column(String(60))
    severity: Mapped[str] = mapped_column(String(20))
    method: Mapped[str] = mapped_column(String(40))  # threshold | rolling_avg | zscore
    expected_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    actual_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    deviation_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    recommended_action: Mapped[str] = mapped_column(Text, default="")
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    incident: Mapped[Incident] = relationship(back_populates="anomalies")


class AgentExecutionLog(Base):
    """One row per agent run: powers the live feed and observability analytics."""
    __tablename__ = "agent_execution_logs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[Optional[str]] = mapped_column(String(36), index=True, nullable=True)
    workflow_id: Mapped[Optional[str]] = mapped_column(String(36), index=True, nullable=True)
    agent_name: Mapped[str] = mapped_column(String(60), index=True)
    status: Mapped[str] = mapped_column(String(20))  # started | success | error
    message: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    api_errors: Mapped[int] = mapped_column(Integer, default=0)   # failed LLM/API calls (the agent fell back)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    output: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class RootCauseReport(Base):
    __tablename__ = "root_cause_reports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    root_cause: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    confirmed_facts: Mapped[list[Any]] = mapped_column(JSON, default=list)
    hypotheses: Mapped[list[Any]] = mapped_column(JSON, default=list)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    alternatives: Mapped[list[Any]] = mapped_column(JSON, default=list)
    impact: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class GeneratedFix(Base):
    __tablename__ = "generated_fixes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    workflow_id: Mapped[Optional[str]] = mapped_column(String(36), index=True, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    stage: Mapped[str] = mapped_column(String(20), default=FixStage.GENERATED.value)
    target_file: Mapped[str] = mapped_column(String(255), default="")
    language: Mapped[str] = mapped_column(String(20), default="sql")
    original_code: Mapped[str] = mapped_column(Text, default="")
    proposed_code: Mapped[str] = mapped_column(Text, default="")
    diff: Mapped[str] = mapped_column(Text, default="")
    explanation: Mapped[str] = mapped_column(Text, default="")
    what_if: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # from real test runs only
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    edited_by_human: Mapped[bool] = mapped_column(Boolean, default=False)
    backup_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    incident: Mapped[Incident] = relationship(back_populates="fixes")


class ValidationResult(Base):
    __tablename__ = "validation_results"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    fix_id: Mapped[str] = mapped_column(ForeignKey("generated_fixes.id"), index=True)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    critical_failed: Mapped[bool] = mapped_column(Boolean, default=True)
    checks: Mapped[list[Any]] = mapped_column(JSON, default=list)
    warnings: Mapped[list[Any]] = mapped_column(JSON, default=list)
    confidence_breakdown: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    before_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    after_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ApprovalHistory(Base):
    __tablename__ = "approval_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    fix_id: Mapped[str] = mapped_column(ForeignKey("generated_fixes.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    decision: Mapped[str] = mapped_column(String(30))  # approve | reject | regenerate | manual_edit
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    fix_version: Mapped[int] = mapped_column(Integer)
    validation_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    filename: Mapped[str] = mapped_column(String(255))
    doc_type: Mapped[str] = mapped_column(String(30))  # md | txt | pdf | sql | py | csv
    category: Mapped[str] = mapped_column(String(40), default="documentation")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|indexed|failed
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    doc_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PostExecutionVerification(Base):
    __tablename__ = "post_execution_verifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    fix_id: Mapped[str] = mapped_column(ForeignKey("generated_fixes.id"), index=True)
    execution_id: Mapped[Optional[str]] = mapped_column(ForeignKey("pipeline_executions.id"))
    anomaly_resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    new_problems: Mapped[list[Any]] = mapped_column(JSON, default=list)
    checks: Mapped[list[Any]] = mapped_column(JSON, default=list)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    kind: Mapped[str] = mapped_column(String(40))  # critical_incident|validation_failed|pending_approval|resolved
    title: Mapped[str] = mapped_column(String(255))
    body: Mapped[str] = mapped_column(Text, default="")
    incident_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class NotificationPreference(Base):
    """Per-user choice of channels for each notification kind. A missing row means the defaults (in-app on, email off)."""
    __tablename__ = "notification_preferences"
    __table_args__ = (UniqueConstraint("user_id", "kind", name="uq_pref_user_kind"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    in_app: Mapped[bool] = mapped_column(Boolean, default=True)
    email: Mapped[bool] = mapped_column(Boolean, default=False)


class NotificationDelivery(Base):
    """One attempt to deliver a notification over an external channel (email, webhook)."""
    __tablename__ = "notification_deliveries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    notification_id: Mapped[str] = mapped_column(ForeignKey("notifications.id"), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    recipient: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(20))  # sent | failed
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
