from agents.data_quality_agent import DataQualityAgent
from agents.log_investigation_agent import LogInvestigationAgent
from agents.rag_documentation_agent import RAGDocumentationAgent
from agents.root_cause_agent import LLMRootCause, RootCauseAgent
from tests.helpers import DOC_CHUNK, EVIL_CHUNK, FakeLLM, FakeRetriever, SQL_ERROR_LOG, base_state, demo_env, merge


def _investigate(art, retriever=None, **kw):
    st = base_state(art, **kw)
    st["anomaly"] = {"anomaly_type": "record_count_drop", "expected_value": 20, "actual_value": 14, "deviation_pct": -30.0}
    for agent in (DataQualityAgent(), LogInvestigationAgent(), RAGDocumentationAgent(retriever=retriever)):
        merge(st, agent.run(st))
    return st


def test_identifies_inner_join_with_facts_separated_from_hypotheses():
    with demo_env() as (tmp, art):
        st = _investigate(art, FakeRetriever([DOC_CHUNK, EVIL_CHUNK]))
        rc = RootCauseAgent().run(st)["root_cause"]
        assert rc["category"] == "inner_join_row_loss" and rc["details"]["join_table"] == "customers"
        assert rc["confidence"] >= 0.85 and any("INNER JOIN" in f for f in rc["confirmed_facts"])
        assert any("silent" in f for f in rc["confirmed_facts"])
        assert rc["hypotheses"] and not set(rc["hypotheses"]) & set(rc["confirmed_facts"])
        assert any("sales_pipeline.md" in e for e in rc["supporting_evidence"])
        assert not any("evil.md" in e for e in rc["supporting_evidence"])
        assert "6 source rows" in rc["impact"] or "6" in rc["impact"]


def test_documentation_raises_confidence():
    with demo_env() as (tmp, art):
        without = RootCauseAgent().run(_investigate(art))["root_cause"]["confidence"]
        with_doc = RootCauseAgent().run(_investigate(art, FakeRetriever([DOC_CHUNK])))["root_cause"]["confidence"]
        assert with_doc > without


def test_similar_incident_memory_improves_diagnosis():
    with demo_env() as (tmp, art):
        st = _investigate(art)
        base = RootCauseAgent().run(st)["root_cause"]["confidence"]
        st["rag_evidence"]["similar_incidents"] = [{"incident_id": "INC-7", "category": "inner_join_row_loss",
                                                    "fix_summary": "INNER->LEFT JOIN"}]
        rc = RootCauseAgent().run(st)["root_cause"]
        assert rc["confidence"] > base and any("INC-7" in e for e in rc["supporting_evidence"])


def test_sql_error_from_logs():
    with demo_env() as (tmp, art):
        st = _investigate(art, logs=SQL_ERROR_LOG)
        st["execution"]["status"] = "failed"
        merge(st, LogInvestigationAgent().run(st))
        rc = RootCauseAgent().run(st)["root_cause"]
        assert rc["category"] == "sql_transformation_error" and "customer_idd" in rc["root_cause"]


def test_undetermined_without_evidence_or_llm_has_low_confidence():
    rc = RootCauseAgent().run({"anomaly": {}, "artifacts": {}})["root_cause"]
    assert rc["category"] == "undetermined" and rc["confidence"] <= 0.15 and not rc["confirmed_facts"]


def test_llm_fallback_is_hypothesis_only_and_capped():
    llm = FakeLLM(LLMRootCause(root_cause="Upstream API changed", hypotheses=["h2"], confidence=0.95))
    rc = RootCauseAgent(llm=llm).run({"anomaly": {}, "artifacts": {}})["root_cause"]
    assert rc["category"] == "llm_hypothesis" and rc["confidence"] <= 0.4 and rc["confirmed_facts"] == []
