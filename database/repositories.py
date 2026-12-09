"""Read-side data access: queries and serialisation of ORM rows into API dictionaries."""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models import (AgentExecutionLog, Anomaly, ApprovalHistory, GeneratedFix, Incident, Notification, Pipeline,
                             PipelineExecution, PostExecutionVerification, RootCauseReport, User, ValidationResult)
from services.pipeline_service import iso, serialize_execution


def user_out(u: User) -> dict[str, Any]:
    return {"id": u.id, "email": u.email, "full_name": u.full_name, "role": u.role, "is_active": u.is_active}


def incident_summary(db: Session, i: Incident) -> dict[str, Any]:
    pipe = db.get(Pipeline, i.pipeline_id)
    return {"id": i.id, "title": i.title, "pipeline_id": i.pipeline_id, "pipeline": pipe.name if pipe else None,
            "severity": i.severity, "problem_type": i.problem_type, "status": i.status,
            "root_cause": i.root_cause_summary, "detected_at": iso(i.detected_at), "resolved_at": iso(i.resolved_at),
            "workflow_id": i.workflow_id}


def validation_dict(v: Optional[ValidationResult]) -> Optional[dict[str, Any]]:
    if v is None:
        return None
    return {"passed": v.passed, "critical_failed": v.critical_failed, "checks": v.checks, "warnings": v.warnings,
            "confidence_breakdown": v.confidence_breakdown, "before_metrics": v.before_metrics,
            "after_metrics": v.after_metrics, "created_at": iso(v.created_at)}


def fix_dict(db: Session, f: GeneratedFix, incident: Optional[Incident] = None) -> dict[str, Any]:
    inc = incident or db.get(Incident, f.incident_id)
    v = db.scalar(select(ValidationResult).where(ValidationResult.fix_id == f.id))
    approvals = db.scalars(select(ApprovalHistory).where(ApprovalHistory.fix_id == f.id).order_by(ApprovalHistory.created_at)).all()
    post = db.scalar(select(PostExecutionVerification).where(PostExecutionVerification.fix_id == f.id))
    can_approve = bool(inc and inc.status == "awaiting_approval" and inc.workflow_id == f.workflow_id
                       and f.stage == "validated" and v and v.passed and not v.critical_failed)
    return {"id": f.id, "incident_id": f.incident_id, "version": f.version, "stage": f.stage, "target_file": f.target_file,
            "language": f.language, "original_code": f.original_code, "proposed_code": f.proposed_code, "diff": f.diff,
            "explanation": f.explanation, "what_if": f.what_if, "confidence": f.confidence,
            "confidence_note": "Confidence is an evidence-based estimate, not a guarantee.",
            "edited_by_human": f.edited_by_human, "backup_path": f.backup_path, "created_at": iso(f.created_at),
            "validation": validation_dict(v), "can_approve": can_approve,
            "approvals": [approval_dict(db, a) for a in approvals],
            "post_execution": None if post is None else {"anomaly_resolved": post.anomaly_resolved,
                                                         "new_problems": post.new_problems, "checks": post.checks,
                                                         "summary": (post.report or {}).get("summary"),
                                                         "execution_id": post.execution_id}}


def approval_dict(db: Session, a: ApprovalHistory) -> dict[str, Any]:
    u = db.get(User, a.user_id)
    return {"id": a.id, "decision": a.decision, "reason": a.reason, "fix_version": a.fix_version,
            "user": u.email if u else a.user_id, "validation_snapshot": a.validation_snapshot, "created_at": iso(a.created_at)}


def log_dict(l: AgentExecutionLog) -> dict[str, Any]:
    return {"id": l.id, "incident_id": l.incident_id, "workflow_id": l.workflow_id, "agent": l.agent_name,
            "status": l.status, "message": l.message, "duration_ms": l.duration_ms, "tokens_in": l.tokens_in,
            "tokens_out": l.tokens_out, "tool_calls": l.tool_calls, "retries": l.retries, "api_errors": l.api_errors, "error": l.error,
            "created_at": iso(l.created_at)}


def incident_detail(db: Session, i: Incident) -> dict[str, Any]:
    ev = i.evidence or {}
    rc = db.scalar(select(RootCauseReport).where(RootCauseReport.incident_id == i.id))
    fixes = db.scalars(select(GeneratedFix).where(GeneratedFix.incident_id == i.id).order_by(GeneratedFix.created_at)).all()
    ex = db.get(PipelineExecution, i.execution_id) if i.execution_id else None
    anomalies = db.scalars(select(Anomaly).where(Anomaly.incident_id == i.id)).all()
    timeline = db.scalars(select(AgentExecutionLog).where(AgentExecutionLog.incident_id == i.id)
                          .order_by(AgentExecutionLog.created_at, AgentExecutionLog.id)).all()
    return {
        "incident": incident_summary(db, i),
        "anomalies": [{"type": a.anomaly_type, "severity": a.severity, "method": a.method, "expected": a.expected_value,
                       "actual": a.actual_value, "deviation_pct": a.deviation_pct, "recommended_action": a.recommended_action,
                       "detected_at": iso(a.detected_at)} for a in anomalies],
        "execution": serialize_execution(ex, include_logs=True) if ex else None,
        "log_findings": ev.get("log_findings"), "data_quality": ev.get("data_quality"), "rag_evidence": ev.get("rag_evidence"),
        "root_cause": None if rc is None else {"root_cause": rc.root_cause, "confidence": rc.confidence,
                                               "confirmed_facts": rc.confirmed_facts, "hypotheses": rc.hypotheses,
                                               "supporting_evidence": (rc.evidence or {}).get("supporting_evidence", []),
                                               "category": (rc.evidence or {}).get("category"),
                                               "alternatives": rc.alternatives, "impact": rc.impact},
        "fixes": [fix_dict(db, f, i) for f in fixes],
        "current_fix_id": next((f.id for f in reversed(fixes) if f.stage != "superseded"), None),
        "escalation_reason": ev.get("escalation_reason"), "errors": ev.get("errors") or [],
        "timeline": [log_dict(l) for l in timeline if l.status != "started"],
    }


def notification_dict(n: Notification) -> dict[str, Any]:
    return {"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "incident_id": n.incident_id,
            "is_read": n.is_read, "created_at": iso(n.created_at)}
