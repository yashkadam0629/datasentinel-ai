"""Phase 5: the 8 demo scenarios run REAL pipeline code through the REAL LangGraph workflow."""
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agents.shared_state import ApprovalDecision
from pipelines.pipeline_simulator import CANONICAL_SQL, PipelineSimulator
from pipelines.scenarios import SCENARIOS
from rag.knowledge_base import build_knowledge_base
from services.fix_service import FixApplier
from services.monitoring_service import MonitoringService

SAMPLES = Path(__file__).resolve().parent.parent / "documents" / "sample_documentation"


@pytest.fixture()
def env(tmp_path):
    sim = PipelineSimulator(tmp_path / "ws", tmp_path / "data", n_sales=1200, task_timeout=0.7, baseline_runs=5)
    kb = build_knowledge_base(embedding_model="hashing", in_memory=True)
    for f in sorted(SAMPLES.glob("*.md")):
        kb.ingestor.ingest(f, document_id=f.stem)
    svc = MonitoringService(sim, kb=kb, checkpointer=MemorySaver(),
                            applier=FixApplier([tmp_path / "ws"], tmp_path / "bk"), approved_roots=[tmp_path / "ws"])
    return sim, svc


@pytest.mark.parametrize("key", list(SCENARIOS))
def test_scenario_triggers_expected_detection_root_cause_and_outcome(env, key):
    _, svc = env
    sc = SCENARIOS[key]
    res = svc.run_scenario(key)
    w, st = res["workflow"], res["workflow"]["state"]
    assert ("awaiting_approval" if w["awaiting_decision"] else w["outcome"]) == sc.expected_outcome
    assert (st.get("anomaly") or {}).get("anomaly_type", "") == sc.expected_detection
    assert (st.get("root_cause") or {}).get("category", "") == sc.expected_root_cause
    assert res["execution"]["run_source"] == "simulator" and "not Airflow" in res["execution"]["label"]
    assert "[SIMULATOR]" in res["execution"]["logs"]


def test_record_drop_is_really_40_percent_and_fix_restores_it(env):
    sim, svc = env
    res = svc.run_scenario("record_drop_40")
    ex, st = res["execution"], res["workflow"]["state"]
    assert round((ex["records_out"] - ex["records_in"]) / ex["records_in"] * 100) == -40
    assert round(st["anomaly"]["deviation_pct"]) <= -25 and st["anomaly"]["severity"] in ("high", "critical")
    assert st["fix"]["what_if"]["proposed_output_rows"] == ex["records_in"] and st["validation"]["passed"]


@pytest.mark.parametrize("key", ["record_drop_40", "sql_error"])
def test_fixable_scenarios_go_approve_apply_rerun_verify(env, key):
    sim, svc = env
    res = svc.run_scenario(key)
    snap = res["workflow"]
    assert snap["awaiting_decision"] and sim.sql_file.read_text() != CANONICAL_SQL.read_text()
    final = svc.workflow.decide(snap["workflow_id"], ApprovalDecision(
        decision="approve", user_id="u1", fix_version=snap["state"]["fix"]["version"]), "engineer")
    st = final["state"]
    assert final["outcome"] == "resolved" and st["fix"]["stage"] == "verified"
    nxt = st["next_execution"]
    assert nxt["status"] == "success" and nxt["records_out"] == res["execution"]["records_in"]  # every source row recovered
    assert st["post_execution"]["anomaly_resolved"] and nxt["run_source"] == "simulator"
    deployed = sim.sql_file.read_text()
    assert "INNER JOIN" not in deployed and "customer_idd" not in deployed and "LEFT JOIN" in deployed
    assert Path(st["fix_application"]["backup_path"]).read_text() != deployed  # backup holds the faulty version


def test_rejecting_leaves_faulty_sql_deployed(env):
    sim, svc = env
    snap = svc.run_scenario("sql_error")["workflow"]
    before = sim.sql_file.read_text()
    final = svc.workflow.decide(snap["workflow_id"], ApprovalDecision(
        decision="reject", user_id="u1", reason="not now", fix_version=snap["state"]["fix"]["version"]), "admin")
    assert final["outcome"] == "rejected" and sim.sql_file.read_text() == before


def test_baseline_history_comes_from_real_runs_and_reset_restores_demo(env, tmp_path):
    sim, _ = env
    hist = sim.history()
    assert len(hist) == 5 and all(h["status"] == "success" and h["run_source"] == "simulator" for h in hist)
    assert len({h["records_out"] for h in hist}) > 1  # varied sizes, not a constant
    sim.run_scenario("sql_error")
    sim.reset_demo()
    assert sim.sql_file.read_text() == CANONICAL_SQL.read_text()
    assert (tmp_path / "data" / "demo" / "sales.csv").exists() and (tmp_path / "data" / "demo" / "README.md").exists()
    assert "SYNTHETIC" in (tmp_path / "data" / "demo" / "README.md").read_text()
    assert not list((tmp_path / "data" / "runs").glob("*")) if (tmp_path / "data" / "runs").exists() else True


def test_unknown_scenario_rejected(env):
    with pytest.raises(ValueError):
        env[0].run_scenario("nope")
