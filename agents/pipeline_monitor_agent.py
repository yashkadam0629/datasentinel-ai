"""Agent 1: Pipeline Monitoring. Fully deterministic (no LLM) numerical detection."""
from __future__ import annotations

from typing import Any

from agents.base_agent import BaseAgent
from agents.shared_state import AnomalyEvent, Severity, WorkflowState
from services.anomaly_detection import SEVERITY_ORDER, Thresholds, detect_all


class PipelineMonitorAgent(BaseAgent):
    name = "pipeline_monitor"
    display_name = "Monitoring Agent"

    def __init__(self, default_thresholds: dict | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.default_thresholds = default_thresholds or {}

    def _run(self, state: WorkflowState) -> dict[str, Any]:
        execution = state.get("execution")
        if not execution:
            raise ValueError("state['execution'] is required")
        th = Thresholds.from_dict(self.default_thresholds, state.get("thresholds"))
        self.track_tool("detect_all")
        detections = detect_all(execution, state.get("history", []), th)

        events = [
            AnomalyEvent(
                pipeline_id=state["pipeline_id"], execution_id=state["execution_id"],
                anomaly_type=d.anomaly_type, severity=Severity(d.severity), method=d.method,
                expected_value=d.expected, actual_value=d.actual, deviation_pct=d.deviation_pct,
                recommended_action=d.recommended_action)
            for d in detections
        ]
        if not events:
            return {"anomaly": None, "anomalies": [], "status": "healthy",
                    "_message": "Execution within normal thresholds; continuing to monitor."}

        primary = max(events, key=lambda e: SEVERITY_ORDER[e.severity.value])
        dev = primary.deviation_pct
        msg = f"Detected {primary.anomaly_type} ({primary.severity.value})"
        if dev is not None and primary.expected_value is not None:
            msg += (f": {dev:+.1f}% vs expected {primary.expected_value:,.0f} "
                    f"(actual {primary.actual_value:,.0f})")
        return {
            "anomaly": primary.model_dump(mode="json"),
            "anomalies": [e.model_dump(mode="json") for e in events],
            "status": "anomaly_detected", "_message": msg,
            "_data": {"anomaly_count": len(events)},
        }


def route_after_monitor(state: WorkflowState) -> str:
    """LangGraph conditional edge: investigate only when an anomaly exists."""
    return "investigate" if state.get("anomaly") else "continue_monitoring"
