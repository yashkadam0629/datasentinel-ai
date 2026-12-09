"""Runs a pipeline execution through the monitoring workflow (scenario -> agents -> incident)."""
from __future__ import annotations

import logging
from typing import Any

from pipelines.pipeline_simulator import PipelineSimulator
from pipelines.scenarios import SCENARIOS
from services.workflow_service import WorkflowRunner

logger = logging.getLogger(__name__)


class MonitoringService:
    """Glue between a pipeline source (the simulator today, Airflow-fetched runs too) and WorkflowRunner."""

    def __init__(self, simulator: PipelineSimulator, pipeline_runner: Any = None, **workflow_kwargs: Any) -> None:
        self.simulator = simulator
        self.workflow = WorkflowRunner(pipeline_runner=pipeline_runner or simulator.as_pipeline_runner(), **workflow_kwargs)
        self.executions: list[dict[str, Any]] = []  # in-memory log; database persistence arrives in Phase 6

    def scenarios(self) -> list[dict]:
        return [s.to_dict() for s in SCENARIOS.values()]

    def run_scenario(self, key: str) -> dict[str, Any]:
        """Really execute the pipeline for a scenario, then monitor it. Returns execution + workflow snapshot."""
        run = self.simulator.run_scenario(key)
        self.executions.append(run.execution)
        snapshot = self.workflow.start(
            pipeline_id=run.pipeline_id, execution_id=run.execution["id"], execution=run.execution,
            history=run.history, artifacts=run.artifacts, quality_rules=run.quality_rules, thresholds=run.thresholds)
        return {"scenario": SCENARIOS[key].to_dict(), "execution": run.execution, "workflow": snapshot}
