from agents.pipeline_monitor_agent import PipelineMonitorAgent, route_after_monitor
from services.anomaly_detection import Thresholds, detect_all, detect_record_anomalies

HIST = [100000] * 7


def _state(records, status="success", history=None, thresholds=None):
    h = [{"status": "success", "records_out": v, "duration_seconds": 300, "quality_score": 98} for v in (history or HIST)]
    return {"pipeline_id": "p", "execution_id": "e", "workflow_id": "w", "incident_id": "i", "history": h,
            "thresholds": thresholds or {},
            "execution": {"status": status, "records_out": records, "duration_seconds": 300, "quality_score": 98}}


def test_forty_percent_drop_is_high_severity():
    out = PipelineMonitorAgent().run(_state(60000))
    a = out["anomaly"]
    assert a["severity"] == "high" and a["anomaly_type"] == "record_count_drop"
    assert round(a["deviation_pct"], 1) == -40.0 and a["expected_value"] == 100000 and a["actual_value"] == 60000
    assert route_after_monitor(out) == "investigate"


def test_sixty_percent_drop_is_critical():
    assert PipelineMonitorAgent().run(_state(40000))["anomaly"]["severity"] == "critical"


def test_normal_run_is_healthy():
    out = PipelineMonitorAgent().run(_state(99000))
    assert out["status"] == "healthy" and route_after_monitor(out) == "continue_monitoring"


def test_zscore_detects_when_percentage_rules_are_loose():
    hist = [100, 102, 98, 101, 99, 100, 101]
    th = Thresholds(record_drop_high_pct=90, record_drop_medium_pct=50, zscore_threshold=3)
    d = detect_record_anomalies(112, hist, th)
    assert len(d) == 1 and d[0].method == "zscore"


def test_failed_status_and_duration_anomaly():
    th = Thresholds()
    ex = {"status": "failed", "records_out": 100000, "duration_seconds": 900, "quality_score": 98}
    hist = [{"status": "success", "records_out": 100000, "duration_seconds": 300, "quality_score": 98}] * 5
    types = {d.anomaly_type for d in detect_all(ex, hist, th)}
    assert {"task_failure", "long_execution"} <= types


def test_per_pipeline_threshold_override():
    out = PipelineMonitorAgent().run(_state(85000, thresholds={"record_drop_medium_pct": 20}))
    assert out["status"] == "healthy"  # -15% is below this pipeline's 20% threshold


def test_failed_runs_excluded_from_baseline():
    hist = [{"status": "failed", "records_out": 1, "duration_seconds": 1}] * 5
    assert detect_all({"status": "success", "records_out": 60000}, hist, Thresholds()) == []


def test_missing_execution_returns_error_not_crash():
    out = PipelineMonitorAgent().run({"pipeline_id": "p", "execution_id": "e"})
    assert out["errors"] and out["status"].startswith("error:")
