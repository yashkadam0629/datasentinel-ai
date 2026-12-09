"""Pipelines: seeding the demo pipelines, creation, serialisation and the dependency graph."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models import Incident, Pipeline, PipelineDependency, PipelineExecution
from pipelines.demo_pipelines import DEMO_PIPELINES

OPEN_STATUSES = {"detected", "investigating", "fix_generated", "fix_validated", "awaiting_approval", "fix_approved",
                 "fix_applied", "escalated", "verification_failed"}
RUNNERS = {"customer_pipeline": "customer_simulator", "sales_pipeline": "sales_simulator"}


class PipelineError(Exception):
    pass


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def seed_demo_pipelines(db: Session) -> list[Pipeline]:
    """Create the two demo pipelines and their dependency (idempotent)."""
    by_name = {p.name: p for p in db.scalars(select(Pipeline))}
    for spec in DEMO_PIPELINES:
        if spec["name"] in by_name:
            continue
        p = Pipeline(id=str(uuid.uuid4()), name=spec["name"], description=spec["description"], source=spec["source"],
                     destination=spec["destination"], run_source="simulator", airflow_dag_id=spec["airflow_dag_id"],
                     config={"runner": RUNNERS[spec["name"]]}, is_demo=True)
        db.add(p)
        by_name[p.name] = p
    db.flush()
    for spec in DEMO_PIPELINES:
        for up in spec["depends_on"]:
            exists = db.scalar(select(PipelineDependency).where(
                PipelineDependency.upstream_id == by_name[up].id, PipelineDependency.downstream_id == by_name[spec["name"]].id))
            if not exists:
                db.add(PipelineDependency(upstream_id=by_name[up].id, downstream_id=by_name[spec["name"]].id))
    db.commit()
    return list(by_name.values())


def create_pipeline(db: Session, *, name: str, description: str, source: str, destination: str,
                    airflow_dag_id: Optional[str], depends_on: list[str], thresholds: dict) -> Pipeline:
    if db.scalar(select(Pipeline).where(Pipeline.name == name)):
        raise PipelineError(f"A pipeline named '{name}' already exists")
    deps = []
    for pid in dict.fromkeys(depends_on):
        dep = db.get(Pipeline, pid)
        if dep is None:
            raise PipelineError(f"Dependency pipeline not found: {pid}")
        deps.append(dep)
    p = Pipeline(id=str(uuid.uuid4()), name=name, description=description, source=source, destination=destination,
                 run_source="airflow" if airflow_dag_id else "simulator", airflow_dag_id=airflow_dag_id,
                 config={"runner": None}, thresholds=thresholds)
    db.add(p)
    db.flush()
    for d in deps:
        db.add(PipelineDependency(upstream_id=d.id, downstream_id=p.id))
    db.commit()
    return p


def latest_execution(db: Session, pipeline_id: str) -> Optional[PipelineExecution]:
    return db.scalar(select(PipelineExecution).where(PipelineExecution.pipeline_id == pipeline_id,
                                                     PipelineExecution.scenario != "baseline")
                     .order_by(PipelineExecution.started_at.desc()).limit(1)) or db.scalar(
        select(PipelineExecution).where(PipelineExecution.pipeline_id == pipeline_id)
        .order_by(PipelineExecution.started_at.desc()).limit(1))


def open_incidents(db: Session, pipeline_id: str) -> list[Incident]:
    return [i for i in db.scalars(select(Incident).where(Incident.pipeline_id == pipeline_id)) if i.status in OPEN_STATUSES]


def pipeline_status(db: Session, p: Pipeline) -> str:
    """healthy | failed | degraded (open incident but last run succeeded) | never_run"""
    last = latest_execution(db, p.id)
    if last is None:
        return "never_run"
    if last.status in ("failed", "timeout"):
        return "failed"
    return "degraded" if open_incidents(db, p.id) else "healthy"


def dependency_graph(db: Session) -> dict[str, Any]:
    pipes = {p.id: p for p in db.scalars(select(Pipeline))}
    edges = [(d.upstream_id, d.downstream_id) for d in db.scalars(select(PipelineDependency))]
    status = {pid: pipeline_status(db, p) for pid, p in pipes.items()}

    def downstream_of(pid: str, seen: set[str]) -> set[str]:
        for u, d in edges:
            if u == pid and d not in seen:
                seen.add(d)
                downstream_of(d, seen)
        return seen
    nodes = [{"id": pid, "name": p.name, "status": status[pid],
              "at_risk_downstream": sorted(pipes[d].name for d in downstream_of(pid, set()))
              if status[pid] in ("failed", "degraded") else []} for pid, p in pipes.items()]
    return {"nodes": nodes, "edges": [{"upstream": pipes[u].name, "downstream": pipes[d].name} for u, d in edges]}


def serialize_pipeline(db: Session, p: Pipeline, detail: bool = False) -> dict[str, Any]:
    last = latest_execution(db, p.id)
    out = {"id": p.id, "name": p.name, "description": p.description, "source": p.source, "destination": p.destination,
           "run_source": p.run_source, "airflow_dag_id": p.airflow_dag_id, "is_demo": p.is_demo,
           "runnable": bool((p.config or {}).get("runner")), "thresholds": p.thresholds or {},
           "status": pipeline_status(db, p), "open_incidents": len(open_incidents(db, p.id)),
           "last_execution": None if last is None else {
               "id": last.id, "status": last.status, "run_source": last.run_source, "scenario": last.scenario,
               "records_in": last.records_in, "records_out": last.records_out, "duration_seconds": last.duration_seconds,
               "quality_score": last.quality_score, "started_at": iso(last.started_at)}}
    if detail:
        ups = db.scalars(select(PipelineDependency).where(PipelineDependency.downstream_id == p.id))
        downs = db.scalars(select(PipelineDependency).where(PipelineDependency.upstream_id == p.id))
        out["upstream"] = [db.get(Pipeline, d.upstream_id).name for d in ups]
        out["downstream"] = [db.get(Pipeline, d.downstream_id).name for d in downs]
        out["executions"] = [serialize_execution(e) for e in db.scalars(
            select(PipelineExecution).where(PipelineExecution.pipeline_id == p.id)
            .order_by(PipelineExecution.started_at.desc()).limit(50))]
    return out


def serialize_execution(e: PipelineExecution, include_logs: bool = False) -> dict[str, Any]:
    d = {"id": e.id, "pipeline_id": e.pipeline_id, "run_source": e.run_source, "scenario": e.scenario, "status": e.status,
         "records_in": e.records_in, "records_out": e.records_out, "duration_seconds": e.duration_seconds,
         "quality_score": e.quality_score, "failed_task": (e.extra or {}).get("failed_task"),
         "label": (e.extra or {}).get("label"), "started_at": iso(e.started_at), "finished_at": iso(e.finished_at)}
    if include_logs:
        d["logs"] = e.logs
    return d
