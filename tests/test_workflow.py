"""Phase 4: LangGraph workflow: routing, pause/resume, retries, escalation, persistence, rollback."""
import tempfile
from pathlib import Path

import pandas as pd
import pytest
from langgraph.checkpoint.memory import MemorySaver

from agents.code_debugging_agent import CodeFix
from agents.human_approval_agent import ApprovalError, ApprovalNotAllowed
from agents.shared_state import ApprovalDecision, WorkflowState
from agents.workflow_graph import (N, route_after_decision, route_after_monitor, route_after_validation)
from integrations.sql_executor import SQLSandbox
from rag.knowledge_base import build_knowledge_base
from services.fix_service import FixApplier
from services.workflow_service import WorkflowRunner, WorkflowStateError
from tests.helpers import BUGGY_SQL, FakeLLM, RULES, base_state, demo_env

GOOD_SQL = BUGGY_SQL.replace("INNER JOIN", "LEFT JOIN")
SAMPLES = Path(__file__).resolve().parent.parent / "documents" / "sample_documentation"


def sql_pipeline_runner(state):
    """Simulates the next real run: executes the CURRENT sql file in the sandbox."""
    art = state["artifacts"]
    tables = {n: pd.read_csv(p) for n, p in art["tables"].items()}
    out = SQLSandbox().run(Path(art["sql_file"]).read_text(), tables)
    path = str(Path(art["sql_file"]).parent.parent / "next_output.csv")
    out.to_csv(path, index=False)
    return {"next_execution": {"id": "e2", "status": "success", "records_out": len(out), "duration_seconds": 10,
                               "quality_score": 100}, "artifacts_update": {"next_output_csv": path}}


def make_runner(tmp, **kw):
    kw.setdefault("checkpointer", MemorySaver())
    events = kw.pop("events", None)
    return WorkflowRunner(applier=FixApplier([tmp], tmp / "bk"), approved_roots=[tmp], event_sink=events.append if events is not None else None, **kw)


def start(runner, art, records_out=14):
    st = base_state(art, records_out=records_out)
    return runner.start(pipeline_id="p1", execution_id="e1", execution=st["execution"], history=st["history"],
                        artifacts=art, quality_rules=RULES)


def decision(snap, kind="approve", user="u1", reason=None):
    return ApprovalDecision(decision=kind, user_id=user, reason=reason, fix_version=snap["state"]["fix"]["version"])


def sql_text(art):
    return Path(art["sql_file"]).read_text()


def agents_run(snap):
    return [e["agent"] for e in snap["state"]["events"] if e["status"] == "success"]


# ---------------------------------- routing & structure ----------------------------------
def test_node_names_do_not_collide_with_state_keys():
    assert not set(N.all()) & set(WorkflowState.__annotations__)


def test_routing_functions():
    assert route_after_monitor({"anomaly": None}) == "healthy"
    assert route_after_monitor({"anomaly": {"x": 1}}) == "investigate"
    assert route_after_monitor({"status": "error:pipeline_monitor"}) == "escalate"
    assert route_after_validation({"status": "validated"}) == "approve"
    assert route_after_validation({"status": "validation_failed", "retry_count": 1, "max_retries": 2}) == "retry"
    assert route_after_validation({"status": "validation_failed", "retry_count": 2, "max_retries": 2}) == "escalate"
    assert route_after_decision({"status": "approved"}) == "apply"
    assert route_after_decision({"status": "awaiting_approval"}) == "wait"  # no decision => keep waiting


# ---------------------------------- main paths ----------------------------------
def test_healthy_execution_ends_without_incident_work():
    with demo_env() as (tmp, art):
        snap = start(make_runner(tmp), art, records_out=20)
        assert snap["outcome"] == "healthy" and not snap["awaiting_decision"] and not snap["state"].get("fix")


def test_pauses_for_approval_and_applies_nothing_until_decision():
    with demo_env() as (tmp, art):
        runner = make_runner(tmp)
        snap = start(runner, art)
        st = snap["state"]
        assert snap["awaiting_decision"] and snap["status"] == "awaiting_approval"
        assert st["fix"]["stage"] == "validated" and st["approval_request"]["diff"]
        assert st["root_cause"]["category"] == "inner_join_row_loss"
        assert sql_text(art) == BUGGY_SQL  # nothing applied yet
        runner.graph.invoke(None, runner._cfg(snap["workflow_id"]))  # resume WITHOUT a decision
        again = runner.get(snap["workflow_id"])
        assert again["awaiting_decision"] and sql_text(art) == BUGGY_SQL


def test_full_happy_path_approve_apply_verify():
    with demo_env() as (tmp, art):
        kb = build_knowledge_base(embedding_model="hashing", in_memory=True)
        for f in sorted(SAMPLES.glob("*.md")):
            kb.ingestor.ingest(f, document_id=f.stem)
        events = []
        runner = make_runner(tmp, kb=kb, pipeline_runner=sql_pipeline_runner, events=events)
        snap = start(runner, art)
        final = runner.decide(snap["workflow_id"], decision(snap), "engineer")
        st = final["state"]
        assert final["outcome"] == "resolved" and st["fix"]["stage"] == "verified"
        assert "LEFT JOIN" in sql_text(art) and Path(st["fix_application"]["backup_path"]).read_text() == BUGGY_SQL
        assert st["next_execution"]["records_out"] == 20 and st["post_execution"]["anomaly_resolved"]
        order = agents_run(final)
        expected = ["pipeline_monitor", "data_quality", "log_investigation", "rag_documentation", "root_cause",
                    "code_debugging", "validation", "human_approval", "apply_fix", "run_next_execution",
                    "post_execution", "workflow"]
        it = iter(order)
        assert all(a in it for a in expected), order  # in order (subsequence)
        assert len(events) == len(st["events"])  # live sink saw every event
        assert kb.memory.find_similar("sales record count drop inner join customers")[0]["outcome"] == "verified"


def test_reject_keeps_files_untouched_and_is_not_trusted_by_memory():
    with demo_env() as (tmp, art):
        kb = build_knowledge_base(embedding_model="hashing", in_memory=True)
        runner = make_runner(tmp, kb=kb)
        snap = start(runner, art)
        final = runner.decide(snap["workflow_id"], decision(snap, "reject", reason="too risky"), "admin")
        assert final["outcome"] == "rejected" and final["state"]["approval"]["reason"] == "too risky"
        assert sql_text(art) == BUGGY_SQL and final["state"]["fix"]["stage"] == "rejected"
        assert kb.memory.find_similar("sales record count drop inner join customers") == []  # verified-only


def test_without_pipeline_runner_awaits_then_verifies_later():
    with demo_env() as (tmp, art):
        runner = make_runner(tmp)
        snap = start(runner, art)
        mid = runner.decide(snap["workflow_id"], decision(snap), "engineer")
        assert mid["outcome"] == "awaiting_verification" and mid["state"]["fix"]["stage"] == "applied"
        good = {"id": "e2", "status": "success", "records_out": 20, "duration_seconds": 10, "quality_score": 100}
        done = runner.verify(snap["workflow_id"], good)
        assert done["outcome"] == "resolved" and done["state"]["fix"]["stage"] == "verified"


def test_failed_verification_then_rollback_restores_original():
    with demo_env() as (tmp, art):
        runner = make_runner(tmp)
        snap = start(runner, art)
        runner.decide(snap["workflow_id"], decision(snap), "engineer")
        bad = {"id": "e2", "status": "success", "records_out": 14, "duration_seconds": 10, "quality_score": 100}
        failed = runner.verify(snap["workflow_id"], bad)
        assert failed["outcome"] == "verification_failed" and failed["state"]["fix"]["stage"] == "applied"
        with pytest.raises(ApprovalNotAllowed):
            runner.rollback(snap["workflow_id"], "v1", "viewer")
        rolled = runner.rollback(snap["workflow_id"], "u1", "engineer")
        assert sql_text(art) == BUGGY_SQL and rolled["outcome"] == "rolled_back"
        assert rolled["state"]["fix"]["stage"] == "rolled_back"


# ---------------------------------- human decisions ----------------------------------
def test_decision_rules_enforced_and_no_double_decision():
    with demo_env() as (tmp, art):
        runner = make_runner(tmp, pipeline_runner=sql_pipeline_runner)
        snap = start(runner, art)
        wid = snap["workflow_id"]
        with pytest.raises(ApprovalNotAllowed):
            runner.decide(wid, decision(snap), "viewer")
        with pytest.raises(ApprovalError):
            runner.decide(wid, ApprovalDecision(decision="approve", user_id="u", fix_version=99), "engineer")
        assert runner.get(wid)["awaiting_decision"]  # failed attempts changed nothing
        runner.decide(wid, decision(snap), "engineer")
        with pytest.raises(WorkflowStateError):
            runner.decide(wid, decision(snap), "engineer")


def test_manual_edit_is_revalidated_then_can_be_approved():
    with demo_env() as (tmp, art):
        runner = make_runner(tmp, pipeline_runner=sql_pipeline_runner)
        snap = start(runner, art)
        edited = GOOD_SQL + "-- reviewed by a human\n"
        again = runner.decide(snap["workflow_id"], decision(snap, "manual_edit"), "engineer", edited)
        st = again["state"]
        assert again["awaiting_decision"] and st["fix"]["version"] == 2 and st["fix"]["edited_by_human"]
        assert st["validation"]["passed"] and sql_text(art) == BUGGY_SQL
        final = runner.decide(snap["workflow_id"], decision(again), "engineer")
        assert final["outcome"] == "resolved" and sql_text(art) == edited


def test_unsafe_manual_edit_is_rejected_before_validation():
    with demo_env() as (tmp, art):
        runner = make_runner(tmp)
        snap = start(runner, art)
        with pytest.raises(ApprovalError):
            runner.decide(snap["workflow_id"], decision(snap, "manual_edit"), "engineer", "DROP TABLE x")
        assert runner.get(snap["workflow_id"])["awaiting_decision"] and sql_text(art) == BUGGY_SQL


def test_regenerate_uses_llm_and_returns_for_approval():
    with demo_env() as (tmp, art):
        alt = GOOD_SQL + "-- regenerated\n"
        runner = make_runner(tmp, llm=FakeLLM(CodeFix(proposed_code=alt, explanation="alt")), pipeline_runner=sql_pipeline_runner)
        snap = start(runner, art)
        again = runner.decide(snap["workflow_id"], decision(snap, "regenerate"), "engineer")
        assert again["awaiting_decision"] and again["state"]["fix"]["version"] == 2
        assert again["state"]["fix"]["proposed_code"] == alt and again["state"]["retry_count"] == 1


# ---------------------------------- retries & escalation ----------------------------------
def test_validation_failure_retries_up_to_limit_then_escalates():
    with demo_env() as (tmp, art):
        art["expected_output_rows"] = 1000  # unreachable => validation always fails
        alt = CodeFix(proposed_code=GOOD_SQL + "-- try\n", explanation="x")
        runner = make_runner(tmp, llm=FakeLLM(alt))
        snap = start(runner, art)
        st = snap["state"]
        assert snap["outcome"] == "escalated" and not snap["awaiting_decision"]
        assert st["retry_count"] == 2 and agents_run(snap).count("validation") == 3
        assert "retry limit" in st["escalation_reason"] and sql_text(art) == BUGGY_SQL


def test_no_alternative_fix_available_escalates_immediately():
    with demo_env() as (tmp, art):
        art["expected_output_rows"] = 1000
        snap = start(make_runner(tmp), art)  # no LLM: the retry cannot produce a new fix
        assert snap["outcome"] == "escalated" and snap["state"]["retry_count"] == 1
        assert "no fix" in snap["state"]["escalation_reason"]


def test_agent_failure_degrades_gracefully_and_escalates_without_crashing():
    with demo_env() as (tmp, art):
        del art["output_csv"]  # data quality agent cannot run
        snap = start(make_runner(tmp), art)
        st = snap["state"]
        assert any(e.startswith("data_quality") for e in st["errors"])
        assert snap["outcome"] == "escalated" and sql_text(art) == BUGGY_SQL


def test_stale_file_blocks_apply_and_escalates():
    with demo_env() as (tmp, art):
        runner = make_runner(tmp, pipeline_runner=sql_pipeline_runner)
        snap = start(runner, art)
        Path(art["sql_file"]).write_text(BUGGY_SQL + "-- someone edited this\n")
        final = runner.decide(snap["workflow_id"], decision(snap), "engineer")
        assert final["outcome"] == "escalated" and "stale" in final["state"]["escalation_reason"].lower()
        assert "LEFT JOIN" not in sql_text(art)


# ---------------------------------- persistence ----------------------------------
def test_paused_workflow_survives_a_new_runner_instance_with_same_checkpointer():
    with demo_env() as (tmp, art):
        saver = MemorySaver()
        first = make_runner(tmp, checkpointer=saver, pipeline_runner=sql_pipeline_runner)
        snap = start(first, art)
        second = make_runner(tmp, checkpointer=saver, pipeline_runner=sql_pipeline_runner)  # simulated restart
        assert second.get(snap["workflow_id"])["awaiting_decision"]
        assert second.decide(snap["workflow_id"], decision(snap), "engineer")["outcome"] == "resolved"
