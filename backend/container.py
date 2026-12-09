"""Application container: builds and owns the long-lived services (simulator, RAG, workflow, bus)."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from backend.config import Settings
from llm.factory import get_llm_provider
from pipelines.pipeline_simulator import PipelineSimulator
from rag.knowledge_base import KnowledgeBase, build_knowledge_base
from services.event_bus import EventBus, event_bus
from services.fix_service import FixApplier
from services.monitoring_service import MonitoringService
from services.notification_service import NotificationService
from validation.code_safety import DEFAULT_APPROVED_ROOTS

logger = logging.getLogger(__name__)


@dataclass
class Container:
    settings: Settings
    kb: KnowledgeBase
    simulator: PipelineSimulator
    monitoring: MonitoringService
    bus: EventBus
    upload_dir: Path
    notifier: NotificationService
    data_runner: Any = None
    pipeline_runner: Any = None   # dispatches verification re-runs to the simulator or the real-data runner
    run_lock: threading.Lock = field(default_factory=threading.Lock)  # simulator workspace is shared

    @property
    def workflow(self):
        return self.monitoring.workflow


def build_container(settings: Settings, *, checkpointer: Any = None, bus: Optional[EventBus] = None) -> Container:
    bus = bus or event_bus
    from validation.quality_rules import set_engine
    set_engine(settings.quality_engine)
    kb = build_knowledge_base(settings.chroma_persist_dir, settings.embedding_model, False,
                              settings.rag_chunk_chars, settings.rag_chunk_overlap)
    sim = PipelineSimulator(Path(settings.workspace_dir), Path(settings.data_dir), n_sales=settings.sim_n_sales,
                            task_timeout=settings.sim_task_timeout)
    sim.workspace.mkdir(parents=True, exist_ok=True)
    if not sim.sql_file.exists():
        sim.reset_demo()  # first run: deploy the canonical SQL and generate demo CSVs
    roots = [*DEFAULT_APPROVED_ROOTS, sim.workspace]
    from pipelines.data_runner import DataRunner
    data_runner = DataRunner(sim.workspace, Path(settings.data_dir), task_timeout=float(settings.sandbox_timeout_seconds) * 4)

    def pipeline_runner(state: dict) -> dict:
        """Verification re-runs go back to whoever produced the run: uploaded real data or the simulator."""
        art = state["artifacts"]
        return (data_runner if art.get("run_source") == "uploaded_data" else sim).rerun(art, state["execution"])

    monitoring = MonitoringService(
        sim, pipeline_runner=pipeline_runner, llm=get_llm_provider(settings), kb=kb, max_retries=settings.workflow_max_retries,
        default_thresholds={"record_drop_high_pct": settings.record_drop_high_pct,
                            "record_drop_medium_pct": settings.record_drop_medium_pct,
                            "duration_increase_pct": settings.duration_increase_pct,
                            "zscore_threshold": settings.zscore_threshold},
        applier=FixApplier(roots, Path(settings.data_dir) / "backups"), approved_roots=roots,
        checkpoint_path=settings.checkpoint_db if checkpointer is None else None, checkpointer=checkpointer,
        event_sink=bus.emit)
    logger.info("Workflow checkpointer: %s; knowledge base: %s", monitoring.workflow.checkpointer_kind, kb.backend)
    from database.database import SessionLocal
    notifier = NotificationService(settings, SessionLocal)
    return Container(settings, kb, sim, monitoring, bus, Path(settings.documents_dir), notifier, data_runner, pipeline_runner)
