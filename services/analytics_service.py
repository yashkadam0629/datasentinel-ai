"""Dashboard and analytics, computed from stored rows only (no fabricated numbers)."""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models import AgentExecutionLog, GeneratedFix, Incident, Pipeline, PipelineExecution
from services.pipeline_service import OPEN_STATUSES, iso, latest_execution, pipeline_status, serialize_execution

AGENTS = [
    ("pipeline_monitor", "Monitoring Agent", "Detects record-count, duration and status anomalies with deterministic statistics.", False),
    ("data_quality", "Data Quality Agent", "Runs configurable pandas quality rules and measures row loss; never modifies data.", False),
    ("log_investigation", "Log Investigation Agent", "Parses tracebacks and task logs; optional LLM interpretation.", True),
    ("rag_documentation", "RAG Agent", "Retrieves cited documentation and similar verified past incidents.", False),
    ("root_cause", "Root Cause Agent", "Correlates all evidence; separates confirmed facts from hypotheses.", True),
    ("code_debugging", "Debugging Agent", "Proposes SQL/Python corrections (proposals only).", True),
    ("validation", "Validation Agent", "Executes proposals in a sandbox and compares before/after.", False),
    ("human_approval", "Approval Agent", "Builds the review package and enforces approval rules.", False),
    ("post_execution", "Post-Execution Agent", "Verifies the applied fix against a real next execution.", False),
]


def _avg(xs: list[float]) -> Optional[float]:
    return round(statistics.fmean(xs), 3) if xs else None


def _finished_logs(db: Session) -> list[AgentExecutionLog]:
    return list(db.scalars(select(AgentExecutionLog).where(AgentExecutionLog.status.in_(["success", "error"]))))


def agent_stats(db: Session) -> list[dict[str, Any]]:
    by: dict[str, list[AgentExecutionLog]] = defaultdict(list)
    for l in _finished_logs(db):
        by[l.agent_name].append(l)
    out = []
    for key, name, desc, llm in AGENTS:
        rows = by.get(key, [])
        ok = [r for r in rows if r.status == "success"]
        last = max(rows, key=lambda r: r.created_at, default=None)
        out.append({"agent": key, "name": name, "description": desc, "can_use_llm": llm, "runs": len(rows),
                    "success_rate": round(len(ok) / len(rows), 3) if rows else None, "errors": len(rows) - len(ok),
                    "avg_duration_ms": _avg([r.duration_ms for r in rows if r.duration_ms is not None]),
                    "tokens_in": sum(r.tokens_in for r in rows), "tokens_out": sum(r.tokens_out for r in rows),
                    "tool_calls": sum(r.tool_calls for r in rows), "retries": sum(r.retries for r in rows),
                    "api_errors": sum(r.api_errors for r in rows),
                    "last_run": iso(last.created_at) if last else None, "last_message": last.message if last else None})
    return out


def workflow_durations(db: Session) -> list[float]:
    spans: dict[str, list] = defaultdict(list)
    for l in db.scalars(select(AgentExecutionLog)):
        if l.workflow_id:
            spans[l.workflow_id].append(l.created_at)
    return [(max(v) - min(v)).total_seconds() for v in spans.values() if len(v) > 1]


def overview(db: Session) -> dict[str, Any]:
    pipes = list(db.scalars(select(Pipeline)))
    statuses = Counter(pipeline_status(db, p) for p in pipes)
    incidents = list(db.scalars(select(Incident)))
    execs = list(db.scalars(select(PipelineExecution).where(PipelineExecution.scenario != "baseline")
                            .order_by(PipelineExecution.started_at.desc())))
    latest_q = [e.quality_score for p in pipes if (e := latest_execution(db, p.id)) and e.quality_score is not None]
    sales_ids = [p.id for p in pipes if p.name == "sales_pipeline"]
    trend = list(db.scalars(select(PipelineExecution).where(PipelineExecution.pipeline_id.in_(sales_ids),
                                                            PipelineExecution.records_out.is_not(None))
                            .order_by(PipelineExecution.started_at).limit(60))) if sales_ids else []
    logs = list(db.scalars(select(AgentExecutionLog).where(AgentExecutionLog.status != "started")
                           .order_by(AgentExecutionLog.created_at.desc()).limit(15)))
    return {
        "total_pipelines": len(pipes), "healthy_pipelines": statuses["healthy"],
        "failed_pipelines": statuses["failed"], "degraded_pipelines": statuses["degraded"],
        "active_incidents": sum(1 for i in incidents if i.status in OPEN_STATUSES),
        "resolved_incidents": sum(1 for i in incidents if i.status == "resolved"),
        "avg_execution_seconds": _avg([e.duration_seconds for e in execs if e.duration_seconds is not None]),
        "overall_quality_score": _avg(latest_q),
        "pipeline_health": dict(statuses),
        "recent_executions": [serialize_execution(e) | {"pipeline": db.get(Pipeline, e.pipeline_id).name} for e in execs[:10]],
        "recent_incidents": [{"id": i.id, "title": i.title, "severity": i.severity, "status": i.status,
                              "detected_at": iso(i.detected_at)} for i in sorted(incidents, key=lambda x: x.detected_at, reverse=True)[:10]],
        "record_volume_trend": [{"at": iso(e.started_at), "records_out": e.records_out, "scenario": e.scenario, "status": e.status} for e in trend],
        "agent_activity": [{"agent": l.agent_name, "status": l.status, "message": l.message, "at": iso(l.created_at)} for l in logs],
    }


def metrics(db: Session) -> dict[str, Any]:
    incidents = list(db.scalars(select(Incident)))
    execs = list(db.scalars(select(PipelineExecution).where(PipelineExecution.scenario != "baseline")))
    fixes = list(db.scalars(select(GeneratedFix)))
    pipes = {p.id: p.name for p in db.scalars(select(Pipeline))}
    resolved = [i for i in incidents if i.resolved_at]
    applied = [f for f in fixes if f.stage in ("applied", "verified", "rolled_back")]
    by_day = Counter(i.detected_at.date().isoformat() for i in incidents)
    reliability = {}
    for pid, name in pipes.items():
        runs = [e for e in execs if e.pipeline_id == pid]
        reliability[name] = {"runs": len(runs), "success_rate": round(sum(e.status == "success" for e in runs) / len(runs), 3) if runs else None}
    quality = [{"at": iso(e.started_at), "quality_score": e.quality_score} for e in sorted(execs, key=lambda e: e.started_at)
              if e.quality_score is not None]
    wf = workflow_durations(db)
    return {
        "incident_frequency": [{"date": d, "count": c} for d, c in sorted(by_day.items())],
        "error_types": [{"type": t, "count": c} for t, c in Counter(i.problem_type for i in incidents).most_common()],
        "incident_status": dict(Counter(i.status for i in incidents)),
        "pipeline_reliability": reliability,
        "avg_resolution_seconds": _avg([(i.resolved_at - i.detected_at).total_seconds() for i in resolved]),
        "data_quality_trend": quality,
        "fix_success_rate": round(sum(f.stage == "verified" for f in applied) / len(applied), 3) if applied else None,
        "fixes_applied": len(applied), "fixes_verified": sum(f.stage == "verified" for f in applied),
        "agents": agent_stats(db), "avg_workflow_seconds": _avg(wf),
    }
