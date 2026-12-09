"""All REST routes. Handlers are thin: validation here, behaviour in services."""
from __future__ import annotations

import json
import logging
import re
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy import func, select

from agents.human_approval_agent import ApprovalError
from api.deps import AppContainer, http_error
from backend.dependencies import DbSession
from backend.security import (Admin, CurrentUser, Engineer, auth_limiter, create_access_token, hash_password, run_limiter,
                              verify_password)
from database.models import (AgentExecutionLog, GeneratedFix, Incident, Notification, NotificationDelivery, Pipeline,
                             PipelineExecution, User)
from database import repositories as repo
from database.schemas import (PreferencesUpdate, DecisionRequest, EditRequest, LoginRequest, PipelineCreate, RegisterRequest, RetrievalTestRequest,
                              RoleUpdate, RunRequest, ThresholdsUpdate, TokenResponse, validate_thresholds)
from pipelines import data_import
from pipelines.scenarios import SCENARIOS
from rag.document_loader import DocumentLoadError
from services import analytics_service, report_service
from services.document_service import DocumentService
from services.incident_service import IncidentConflict, IncidentService
from services import notification_service as notif
from services.pipeline_service import (PipelineError, create_pipeline, dependency_graph, serialize_execution, serialize_pipeline)
from services.workflow_service import WorkflowNotFound, WorkflowStateError

logger = logging.getLogger("audit.api")
router = APIRouter(prefix="/api")
DOMAIN_ERRORS = (IncidentConflict, WorkflowStateError, WorkflowNotFound, ApprovalError, PipelineError, LookupError)


# ---------------------------------------------------------------- auth
@router.post("/auth/register", response_model=TokenResponse, tags=["auth"], dependencies=[Depends(auth_limiter)])
def register(body: RegisterRequest, db: DbSession) -> dict:
    """The first account becomes admin (bootstrap); later self-registrations are viewers. Admins promote users."""
    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(409, "Email already registered")
    first = db.scalar(select(func.count()).select_from(User)) == 0
    user = User(email=body.email, full_name=body.full_name, hashed_password=hash_password(body.password),
                role="admin" if first else "viewer")
    db.add(user)
    db.commit()
    logger.info("REGISTER user=%s role=%s", user.id, user.role)
    return {"access_token": create_access_token(user), "user": repo.user_out(user)}


@router.post("/auth/login", response_model=TokenResponse, tags=["auth"], dependencies=[Depends(auth_limiter)])
def login(body: LoginRequest, db: DbSession) -> dict:
    user = db.scalar(select(User).where(User.email == body.email))
    if not user or not user.is_active or not verify_password(body.password, user.hashed_password):
        logger.warning("LOGIN FAILED email=%s", body.email)
        raise HTTPException(401, "Invalid email or password")
    return {"access_token": create_access_token(user), "user": repo.user_out(user)}


@router.get("/auth/me", tags=["auth"])
def me(user: CurrentUser) -> dict:
    return repo.user_out(user)


@router.get("/users", tags=["auth"])
def list_users(db: DbSession, _: Admin) -> list[dict]:
    return [repo.user_out(u) for u in db.scalars(select(User).order_by(User.created_at))]


@router.patch("/users/{user_id}/role", tags=["auth"])
def set_role(user_id: str, body: RoleUpdate, db: DbSession, admin: Admin) -> dict:
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if u.id == admin.id and body.role != "admin":
        raise HTTPException(409, "Admins cannot demote themselves")
    u.role = body.role
    db.commit()
    logger.info("ROLE CHANGE target=%s role=%s by=%s", u.id, u.role, admin.id)
    return repo.user_out(u)


# ---------------------------------------------------------------- dashboard / analytics
@router.get("/dashboard/overview", tags=["dashboard"])
def dashboard(db: DbSession, _: CurrentUser) -> dict:
    return analytics_service.overview(db)


@router.get("/analytics/metrics", tags=["dashboard"])
def analytics(db: DbSession, _: CurrentUser) -> dict:
    return analytics_service.metrics(db)


@router.get("/agents", tags=["agents"])
def agents(db: DbSession, _: CurrentUser) -> list[dict]:
    return analytics_service.agent_stats(db)


@router.get("/agents/events", tags=["agents"])
def recent_events(c: AppContainer, _: CurrentUser) -> list[dict]:
    return list(c.bus._history)  # noqa: SLF001 - recent real events (also replayed on WebSocket connect)


@router.get("/agents/logs", tags=["agents"])
def agent_logs(db: DbSession, _: CurrentUser, agent: Optional[str] = None, incident_id: Optional[str] = None,
               status: Optional[str] = None, limit: int = Query(100, ge=1, le=500)) -> list[dict]:
    q = select(AgentExecutionLog).where(AgentExecutionLog.status != "started")
    if agent:
        q = q.where(AgentExecutionLog.agent_name == agent)
    if incident_id:
        q = q.where(AgentExecutionLog.incident_id == incident_id)
    if status:
        q = q.where(AgentExecutionLog.status == status)
    return [repo.log_dict(l) for l in db.scalars(q.order_by(AgentExecutionLog.created_at.desc()).limit(limit))]


# ---------------------------------------------------------------- pipelines
@router.get("/pipelines", tags=["pipelines"])
def pipelines(db: DbSession, _: CurrentUser) -> list[dict]:
    return [serialize_pipeline(db, p) for p in db.scalars(select(Pipeline).order_by(Pipeline.name))]


@router.get("/pipelines/dependencies", tags=["pipelines"])
def dependencies(db: DbSession, _: CurrentUser) -> dict:
    return dependency_graph(db)


@router.post("/pipelines", status_code=201, tags=["pipelines"])
def add_pipeline(body: PipelineCreate, db: DbSession, _: Engineer) -> dict:
    try:
        p = create_pipeline(db, **body.model_dump())
    except PipelineError as exc:
        raise HTTPException(409, str(exc)) from exc
    return serialize_pipeline(db, p, detail=True)


@router.get("/pipelines/{pipeline_id}", tags=["pipelines"])
def pipeline_detail(pipeline_id: str, db: DbSession, _: CurrentUser) -> dict:
    p = db.get(Pipeline, pipeline_id)
    if not p:
        raise HTTPException(404, "Pipeline not found")
    return serialize_pipeline(db, p, detail=True)


@router.patch("/pipelines/{pipeline_id}/thresholds", tags=["pipelines"])
def update_thresholds(pipeline_id: str, body: ThresholdsUpdate, db: DbSession, _: Engineer) -> dict:
    p = db.get(Pipeline, pipeline_id)
    if not p:
        raise HTTPException(404, "Pipeline not found")
    p.thresholds = body.thresholds
    db.commit()
    return serialize_pipeline(db, p)


@router.get("/pipelines/{pipeline_id}/executions/{execution_id}", tags=["pipelines"])
def execution_detail(pipeline_id: str, execution_id: str, db: DbSession, _: CurrentUser) -> dict:
    e = db.get(PipelineExecution, execution_id)
    if not e or e.pipeline_id != pipeline_id:
        raise HTTPException(404, "Execution not found")
    return serialize_execution(e, include_logs=True)


@router.post("/pipelines/{pipeline_id}/run", tags=["pipelines"], dependencies=[Depends(run_limiter)])
def run_pipeline(pipeline_id: str, body: RunRequest, db: DbSession, c: AppContainer, _: Engineer) -> dict:
    """Run a pipeline through the SIMULATOR (labelled as such) and monitor it with the agent workflow."""
    p = db.get(Pipeline, pipeline_id)
    if not p:
        raise HTTPException(404, "Pipeline not found")
    try:
        return IncidentService(db, c).run_pipeline(p, body.scenario)
    except DOMAIN_ERRORS as exc:
        raise http_error(exc) from exc


# ---------------------------------------------------------------- real data (user uploads)
async def _save_upload(file: UploadFile) -> Path:
    """Stream an upload to a temp file with a hard size cap."""
    tmp = Path(tempfile.mkstemp(suffix=".csv")[1])
    size = 0
    with tmp.open("wb") as fh:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > data_import.MAX_BYTES:
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, f"File is larger than {data_import.MAX_BYTES // (1024 * 1024)} MB")
            fh.write(chunk)
    return tmp


@router.get("/data/fields", tags=["real data"])
def data_fields(_: CurrentUser) -> dict:
    """Fields the pipeline needs, so the UI can build the column-mapping form."""
    return {"required": data_import.REQUIRED, "optional": data_import.OPTIONAL, "help": data_import.FIELD_HELP,
            "max_rows": data_import.MAX_ROWS, "max_mb": data_import.MAX_BYTES // (1024 * 1024)}


@router.post("/data/preview", tags=["real data"])
async def data_preview(_: Engineer, file: UploadFile = File(...)) -> dict:
    """Read a CSV and suggest which column plays which role. Nothing is stored or run."""
    tmp = await _save_upload(file)
    try:
        df = data_import.read_csv_file(tmp)
    except data_import.ImportError_ as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        tmp.unlink(missing_ok=True)
    mapping, preset = data_import.suggest_mapping(list(df.columns))
    return {"filename": file.filename, "rows": len(df), "columns": list(df.columns),
            "sample": df.head(5).fillna("").to_dict(orient="records"), "suggested_mapping": mapping, "preset": preset}


@router.post("/data/runs", tags=["real data"], dependencies=[Depends(run_limiter)])
async def run_on_data(db: DbSession, c: AppContainer, _: Engineer, file: UploadFile = File(...),
                      mapping: str = Form(...)) -> dict:
    """Run the real pipeline on an uploaded CSV and monitor it. `mapping` is JSON: {field: column | [columns]}."""
    try:
        m = json.loads(mapping)
        if not isinstance(m, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "mapping must be a JSON object") from None
    tmp = await _save_upload(file)
    try:
        raw = data_import.read_csv_file(tmp)
        imported = data_import.build_frames(raw, m)
    except data_import.ImportError_ as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        tmp.unlink(missing_ok=True)
    try:
        return IncidentService(db, c).run_uploaded(imported, file.filename or "upload.csv")
    except DOMAIN_ERRORS as exc:
        raise http_error(exc) from exc


# ---------------------------------------------------------------- demo scenarios
@router.get("/demo/scenarios", tags=["demo"])
def scenarios(_: CurrentUser) -> list[dict]:
    return [s.to_dict() for s in SCENARIOS.values()]


@router.post("/demo/scenarios/{key}/run", tags=["demo"], dependencies=[Depends(run_limiter)])
def run_scenario(key: str, db: DbSession, c: AppContainer, _: Engineer) -> dict:
    if key not in SCENARIOS:
        raise HTTPException(404, f"Unknown scenario '{key}'")
    p = db.scalar(select(Pipeline).where(Pipeline.name == "sales_pipeline"))
    if not p:
        raise HTTPException(409, "Demo pipelines are not seeded")
    try:
        return IncidentService(db, c).run_pipeline(p, key)
    except DOMAIN_ERRORS as exc:
        raise http_error(exc) from exc


@router.post("/demo/reset", tags=["demo"])
def reset_demo(db: DbSession, c: AppContainer, admin: Admin) -> dict:
    """Restore the canonical SQL and demo data; remove demo executions/incidents so the demo starts clean.
    Knowledge-base documents and users are kept."""
    from database.models import (Anomaly, ApprovalHistory, PostExecutionVerification, RootCauseReport, ValidationResult)
    demo_ids = [p.id for p in db.scalars(select(Pipeline).where(Pipeline.is_demo.is_(True)))]
    inc_ids = [i.id for i in db.scalars(select(Incident).where(Incident.pipeline_id.in_(demo_ids)))]
    fix_ids = [f.id for f in db.scalars(select(GeneratedFix).where(GeneratedFix.incident_id.in_(inc_ids)))] if inc_ids else []
    note_ids = [n.id for n in db.scalars(select(Notification).where(Notification.incident_id.in_(inc_ids)))] if inc_ids else []
    with c.run_lock:
        c.simulator.reset_demo()
        for iid in inc_ids:
            c.kb.memory.forget(iid)
        if note_ids:
            db.query(NotificationDelivery).filter(NotificationDelivery.notification_id.in_(note_ids)).delete(synchronize_session=False)
        for model, col, ids in [(ValidationResult, ValidationResult.fix_id, fix_ids), (ApprovalHistory, ApprovalHistory.fix_id, fix_ids),
                                (PostExecutionVerification, PostExecutionVerification.fix_id, fix_ids),
                                (GeneratedFix, GeneratedFix.incident_id, inc_ids), (Anomaly, Anomaly.incident_id, inc_ids),
                                (RootCauseReport, RootCauseReport.incident_id, inc_ids),
                                (AgentExecutionLog, AgentExecutionLog.incident_id, inc_ids),
                                (Notification, Notification.incident_id, inc_ids)]:
            if ids:
                db.query(model).filter(col.in_(ids)).delete(synchronize_session=False)
        if inc_ids:
            db.query(Incident).filter(Incident.id.in_(inc_ids)).delete(synchronize_session=False)
        if demo_ids:
            db.query(PipelineExecution).filter(PipelineExecution.pipeline_id.in_(demo_ids)).delete(synchronize_session=False)
        db.commit()
    logger.info("DEMO RESET by %s", admin.id)
    return {"reset": True, "removed_incidents": len(inc_ids)}


# ---------------------------------------------------------------- incidents
@router.get("/incidents", tags=["incidents"])
def incidents(db: DbSession, _: CurrentUser, status: Optional[str] = None, severity: Optional[str] = None,
              pipeline_id: Optional[str] = None, limit: int = Query(100, ge=1, le=500)) -> list[dict]:
    q = select(Incident)
    if status:
        q = q.where(Incident.status == status)
    if severity:
        q = q.where(Incident.severity == severity)
    if pipeline_id:
        q = q.where(Incident.pipeline_id == pipeline_id)
    return [repo.incident_summary(db, i) for i in db.scalars(q.order_by(Incident.detected_at.desc()).limit(limit))]


def _incident(db, incident_id: str) -> Incident:
    i = db.get(Incident, incident_id)
    if not i:
        raise HTTPException(404, "Incident not found")
    return i


@router.get("/incidents/{incident_id}", tags=["incidents"])
def incident_detail(incident_id: str, db: DbSession, _: CurrentUser) -> dict:
    return repo.incident_detail(db, _incident(db, incident_id))


@router.post("/incidents/{incident_id}/investigate", tags=["incidents"])
def reinvestigate(incident_id: str, db: DbSession, c: AppContainer, _: Engineer) -> dict:
    try:
        return repo.incident_summary(db, IncidentService(db, c).investigate(_incident(db, incident_id)))
    except DOMAIN_ERRORS as exc:
        raise http_error(exc) from exc


@router.post("/incidents/{incident_id}/verify", tags=["incidents"])
def verify_incident(incident_id: str, db: DbSession, c: AppContainer, _: Engineer) -> dict:
    try:
        return repo.incident_summary(db, IncidentService(db, c).verify(_incident(db, incident_id)))
    except DOMAIN_ERRORS as exc:
        raise http_error(exc) from exc


@router.post("/incidents/{incident_id}/rollback", tags=["incidents"])
def rollback(incident_id: str, db: DbSession, c: AppContainer, user: Engineer) -> dict:
    try:
        return repo.incident_summary(db, IncidentService(db, c).rollback(_incident(db, incident_id), user))
    except DOMAIN_ERRORS as exc:
        raise http_error(exc) from exc


@router.get("/incidents/{incident_id}/report", tags=["reports"])
def report(incident_id: str, db: DbSession, _: CurrentUser, format: str = Query("json", pattern="^(json|csv|pdf)$")):
    rep = report_service.build_report(db, _incident(db, incident_id))
    if format == "json":
        return rep
    name = re.sub(r"[^A-Za-z0-9_-]", "_", rep["incident"]["id"])
    if format == "csv":
        return Response(report_service.to_csv(rep), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="incident_{name}.csv"'})
    return Response(report_service.to_pdf(rep), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="incident_{name}.pdf"'})


# ---------------------------------------------------------------- fixes
@router.get("/fixes/pending", tags=["fixes"])
def pending_fixes(db: DbSession, _: CurrentUser) -> list[dict]:
    incs = db.scalars(select(Incident).where(Incident.status == "awaiting_approval").order_by(Incident.detected_at.desc()))
    out = []
    for i in incs:
        f = db.scalar(select(GeneratedFix).where(GeneratedFix.incident_id == i.id, GeneratedFix.workflow_id == i.workflow_id)
                      .order_by(GeneratedFix.version.desc()))
        if f:
            out.append(repo.fix_dict(db, f, i) | {"incident": repo.incident_summary(db, i)})
    return out


@router.get("/fixes/{fix_id}", tags=["fixes"])
def fix_detail(fix_id: str, db: DbSession, c: AppContainer, _: CurrentUser) -> dict:
    try:
        f, i = IncidentService(db, c).fix_for(fix_id)
    except LookupError as exc:
        raise HTTPException(404, "Fix not found") from exc
    return repo.fix_dict(db, f, i) | {"incident": repo.incident_summary(db, i)}


def _decide(db, c, fix_id, user, decision, body, code=None) -> dict:
    try:
        inc = IncidentService(db, c).decide(fix_id, user, decision, body.reason, code, body.fix_version)
    except DOMAIN_ERRORS as exc:
        raise http_error(exc) from exc
    return repo.incident_detail(db, inc)


@router.post("/fixes/{fix_id}/approve", tags=["fixes"])
def approve(fix_id: str, body: DecisionRequest, db: DbSession, c: AppContainer, user: Engineer) -> dict:
    return _decide(db, c, fix_id, user, "approve", body)


@router.post("/fixes/{fix_id}/reject", tags=["fixes"])
def reject(fix_id: str, body: DecisionRequest, db: DbSession, c: AppContainer, user: Engineer) -> dict:
    return _decide(db, c, fix_id, user, "reject", body)


@router.post("/fixes/{fix_id}/regenerate", tags=["fixes"])
def regenerate(fix_id: str, body: DecisionRequest, db: DbSession, c: AppContainer, user: Engineer) -> dict:
    return _decide(db, c, fix_id, user, "regenerate", body)


@router.post("/fixes/{fix_id}/edit", tags=["fixes"])
def edit(fix_id: str, body: EditRequest, db: DbSession, c: AppContainer, user: Engineer) -> dict:
    """Submit a human-edited version; it is re-validated before it can be approved."""
    return _decide(db, c, fix_id, user, "manual_edit", body, body.code)


@router.post("/fixes/{fix_id}/revalidate", tags=["fixes"])
def revalidate(fix_id: str, db: DbSession, c: AppContainer, _: Engineer) -> dict:
    try:
        return repo.incident_detail(db, IncidentService(db, c).revalidate(fix_id))
    except DOMAIN_ERRORS as exc:
        raise http_error(exc) from exc


# ---------------------------------------------------------------- knowledge base
@router.get("/documents", tags=["knowledge"])
def documents(db: DbSession, c: AppContainer, _: CurrentUser) -> list[dict]:
    return [{"id": d.id, "filename": d.filename, "doc_type": d.doc_type, "category": d.category, "status": d.status,
             "chunk_count": d.chunk_count, "error": d.error, "uploaded_at": d.uploaded_at.isoformat()}
            for d in DocumentService(db, c.kb, c.upload_dir).list()]


@router.post("/documents", status_code=201, tags=["knowledge"])
async def upload_document(db: DbSession, c: AppContainer, _: Engineer, file: UploadFile = File(...),
                          category: Optional[str] = Query(None, max_length=40)) -> dict:
    content = await file.read(10 * 1024 * 1024 + 1)
    try:
        d = DocumentService(db, c.kb, c.upload_dir).upload(file.filename or "upload", content, category)
    except DocumentLoadError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": d.id, "filename": d.filename, "status": d.status, "chunk_count": d.chunk_count, "error": d.error,
            "category": d.category}


@router.delete("/documents/{document_id}", status_code=204, tags=["knowledge"])
def delete_document(document_id: str, db: DbSession, c: AppContainer, _: Engineer) -> Response:
    if not DocumentService(db, c.kb, c.upload_dir).delete(document_id):
        raise HTTPException(404, "Document not found")
    return Response(status_code=204)


@router.post("/knowledge/search", tags=["knowledge"])
def retrieval_test(body: RetrievalTestRequest, c: AppContainer, _: CurrentUser) -> dict:
    """Retrieval tester: shows exactly what the RAG agent would retrieve, with relevance scores."""
    filters = {"category": body.category} if body.category else None
    hits = c.kb.retriever.retrieve(body.query, k=body.k, filters=filters)
    floor = c.kb.min_relevance
    return {"query": body.query, "min_relevance": floor,
            "results": [h | {"above_threshold": h["score"] >= floor} for h in hits],
            "note": "Results below min_relevance are shown for tuning but the RAG agent ignores them."}


@router.get("/knowledge/status", tags=["knowledge"])
def knowledge_status(c: AppContainer, _: CurrentUser) -> dict:
    return c.kb.status()


# ---------------------------------------------------------------- notifications
@router.get("/notifications", tags=["notifications"])
def notifications(db: DbSession, user: CurrentUser, unread_only: bool = False) -> list[dict]:
    """In-app notifications, filtered by the caller's preferences (kinds switched off are hidden)."""
    prefs = notif.get_prefs(db, user.id)
    hidden = [k for k, v in prefs.items() if not v["in_app"]]
    q = select(Notification).order_by(Notification.created_at.desc()).limit(100)
    if hidden:
        q = q.where(Notification.kind.not_in(hidden))
    if unread_only:
        q = q.where(Notification.is_read.is_(False))
    return [repo.notification_dict(n) for n in db.scalars(q)]


@router.post("/notifications/read", tags=["notifications"])
def mark_read(db: DbSession, _: CurrentUser) -> dict:
    n = db.query(Notification).filter(Notification.is_read.is_(False)).update({"is_read": True})
    db.commit()
    return {"marked": n}


@router.get("/notifications/preferences", tags=["notifications"])
def get_preferences(db: DbSession, c: AppContainer, user: CurrentUser) -> dict:
    return {"kinds": notif.KINDS, "preferences": notif.get_prefs(db, user.id), "channels": c.notifier.status(),
            "email_address": user.email}


@router.put("/notifications/preferences", tags=["notifications"])
def put_preferences(body: PreferencesUpdate, db: DbSession, c: AppContainer, user: CurrentUser) -> dict:
    try:
        prefs = notif.set_prefs(db, user.id, {k: v.model_dump() for k, v in body.preferences.items()})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"kinds": notif.KINDS, "preferences": prefs, "channels": c.notifier.status(), "email_address": user.email}


@router.get("/notifications/deliveries", tags=["notifications"])
def deliveries(db: DbSession, _: Admin, limit: int = Query(50, ge=1, le=200)) -> list[dict]:
    rows = db.scalars(select(NotificationDelivery).order_by(NotificationDelivery.created_at.desc()).limit(limit))
    return [{"id": d.id, "notification_id": d.notification_id, "channel": d.channel, "recipient": d.recipient,
             "status": d.status, "error": d.error, "created_at": d.created_at.isoformat()} for d in rows]


@router.post("/notifications/test", tags=["notifications"])
def test_notification(db: DbSession, c: AppContainer, admin: Admin) -> list[dict]:
    """Send a test message over every configured channel (email goes to the admin's own address)."""
    return c.notifier.send_test(db, admin.email)
