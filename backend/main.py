"""FastAPI entrypoint: REST API, authenticated WebSocket feed, and the static frontend."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from api.routes import router
from backend.config import BASE_DIR, get_settings
from backend.container import build_container
from backend.dependencies import AppSettings, DbSession
from backend.logging_config import setup_logging
from backend.security import ROLE_RANK, user_from_token
from database.database import SessionLocal, init_db
from services.event_bus import event_bus
from services.pipeline_service import seed_demo_pipelines

settings = get_settings()
setup_logging(settings.debug)
logger = logging.getLogger("datasentinel")
FRONTEND_DIR = Path(BASE_DIR) / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with SessionLocal() as db:
        seed_demo_pipelines(db)
    app.state.container = build_container(get_settings(), bus=event_bus)
    event_bus.loop = asyncio.get_running_loop()
    if settings.secret_key.get_secret_value() == "dev-only-insecure-key" and settings.app_env != "development":
        logger.error("SECRET_KEY is the insecure default; set a strong value before deploying")
    logger.info("%s started (env=%s)", settings.app_name, settings.app_env)
    yield
    event_bus.loop = None


app = FastAPI(title=settings.app_name, version="0.6.0", lifespan=lifespan,
              description="Agentic AI data pipeline monitoring and self-healing platform.")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:8000", "http://127.0.0.1:8000"],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.include_router(router)


@app.get("/api/health", tags=["system"])
def health(db: DbSession) -> dict:
    """Unauthenticated liveness plus real dependency checks (no secrets, no detail beyond up/down)."""
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:  # noqa: BLE001
        logger.error("DB health check failed: %s", exc)
        db_ok = False
    c = getattr(app.state, "container", None)
    kb = c.kb.status() if c else {"ok": False}
    return {"status": "ok" if db_ok and kb.get("ok") else "degraded", "database": db_ok, "vector_store": kb.get("ok", False),
            "workflow_checkpointer": c.workflow.checkpointer_kind if c else None}


@app.get("/api/settings/status", tags=["system"])
def settings_status(cfg: AppSettings) -> dict:
    """Configuration status for the Settings page. API keys are never returned."""
    out = cfg.public_summary()
    c = getattr(app.state, "container", None)
    if c:
        out["knowledge_base"] = c.kb.status()
        out["workflow_checkpointer"] = c.workflow.checkpointer_kind
        out["notification_channels"] = c.notifier.status() | {"smtp_host": cfg.smtp_host if cfg.email_configured() else None}
    out["pipeline_execution_mode"] = "airflow" if cfg.airflow_enabled else "simulator (labelled)"
    return out


@app.websocket("/ws/events")
async def ws_events(ws: WebSocket, token: str = Query("")) -> None:
    """Live agent/workflow events. Requires a valid JWT in ?token= (browsers cannot set WS headers)."""
    with SessionLocal() as db:
        user = user_from_token(db, token) if token else None
        allowed = bool(user) and ROLE_RANK.get(user.role, -1) >= 0
    if not allowed:
        await ws.close(code=4401)
        return
    await event_bus.connect(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        event_bus.disconnect(ws)


app.mount("/css", StaticFiles(directory=FRONTEND_DIR / "css"), name="css")
app.mount("/js", StaticFiles(directory=FRONTEND_DIR / "js"), name="js")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")
