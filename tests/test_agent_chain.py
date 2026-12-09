"""Integration: all agents chained manually (LangGraph wiring arrives in Phase 4)."""
from pathlib import Path

from agents.code_debugging_agent import CodeDebuggingAgent
from agents.data_quality_agent import DataQualityAgent
from agents.human_approval_agent import HumanApprovalAgent
from agents.log_investigation_agent import LogInvestigationAgent
from agents.pipeline_monitor_agent import PipelineMonitorAgent, route_after_monitor
from agents.post_execution_agent import PostExecutionAgent
from agents.rag_documentation_agent import RAGDocumentationAgent
from agents.root_cause_agent import RootCauseAgent
from agents.shared_state import ApprovalDecision
from agents.validation_agent import ValidationAgent
from services.fix_service import FixApplier
from tests.helpers import DOC_CHUNK, FakeRetriever, base_state, demo_env, merge


def test_full_chain_from_anomaly_to_verified_fix():
    with demo_env() as (tmp, art):
        st = base_state(art, records_out=14)
        st["history"] = [{"status": "success", "records_out": 20, "duration_seconds": 10, "quality_score": 100}] * 7
        merge(st, PipelineMonitorAgent().run(st))
        assert route_after_monitor(st) == "investigate"
        for agent in (DataQualityAgent(), LogInvestigationAgent(), RAGDocumentationAgent(retriever=FakeRetriever([DOC_CHUNK])),
                      RootCauseAgent(), CodeDebuggingAgent(approved_roots=[tmp]), ValidationAgent(), HumanApprovalAgent()):
            merge(st, agent.run(st))
            assert not st["errors"], st["errors"]
        assert st["root_cause"]["category"] == "inner_join_row_loss" and st["status"] == "awaiting_approval"

        decision = ApprovalDecision(decision="approve", user_id="u1", fix_version=st["fix"]["version"])
        merge(st, HumanApprovalAgent().apply_decision(st, decision, "engineer"))
        info = FixApplier(approved_roots=[tmp], backup_dir=tmp / "bk").apply(st["fix"], st["approval"])
        st["fix"]["stage"] = "applied"
        st["fix_application"] = info
        assert "LEFT JOIN" in Path(art["sql_file"]).read_text()

        st["next_execution"] = {"id": "e2", "status": "success", "records_out": 20, "duration_seconds": 10, "quality_score": 100}
        merge(st, PostExecutionAgent().run(st))
        assert st["fix"]["stage"] == "verified" and st["status"] == "resolved"
        stages = [e["agent"] for e in st["events"] if e["status"] == "success"]
        assert stages[:3] == ["pipeline_monitor", "data_quality", "log_investigation"]
