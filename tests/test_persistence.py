"""Workflow state and incidents must survive an application restart (real SqliteSaver checkpoints)."""
from sqlalchemy import select

from backend.config import get_settings
from backend.container import build_container
from backend.security import hash_password
from database.database import SessionLocal, init_db
from database.models import GeneratedFix, Incident, Pipeline, User
from services.incident_service import IncidentService
from services.pipeline_service import seed_demo_pipelines


def test_pending_approval_survives_restart():
    init_db()
    settings = get_settings()
    with SessionLocal() as db:
        seed_demo_pipelines(db)
        user = db.scalar(select(User).where(User.email == "restart@x.io"))
        if not user:
            user = User(email="restart@x.io", hashed_password=hash_password("password123"), role="engineer")
            db.add(user)
            db.commit()
        pipe = db.scalar(select(Pipeline).where(Pipeline.name == "sales_pipeline"))
        first = build_container(settings)
        assert first.workflow.checkpointer_kind == "sqlite"
        out = IncidentService(db, first).run_pipeline(pipe, "record_drop_40")
        iid = out["incident_id"]
        del first  # "process exits"

        second = build_container(settings)  # fresh WorkflowRunner, same checkpoint file + database
        svc = IncidentService(db, second)
        inc = db.get(Incident, iid)
        assert inc.status == "awaiting_approval"
        snap = second.workflow.get(inc.workflow_id)
        assert snap["awaiting_decision"], "paused workflow must be restored from the checkpoint"
        fix = db.scalar(select(GeneratedFix).where(GeneratedFix.incident_id == iid))
        resolved = svc.decide(fix.id, user, "approve", "approved after restart")
        assert resolved.status == "resolved"
        second.simulator.reset_demo()
