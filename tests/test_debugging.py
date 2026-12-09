from pathlib import Path

from agents.code_debugging_agent import CodeDebuggingAgent, CodeFix
from tests.helpers import FakeLLM, base_state, demo_env

RC = {"category": "inner_join_row_loss", "root_cause": "x", "details": {"join_table": "customers"}, "confidence": 0.9}


def _state(art):
    st = base_state(art)
    st["root_cause"] = RC
    return st


def test_deterministic_inner_to_left_join_proposal_does_not_touch_file():
    with demo_env() as (tmp, art):
        original = Path(art["sql_file"]).read_text()
        out = CodeDebuggingAgent(approved_roots=[tmp]).run(_state(art))
        fix = out["fix"]
        assert "LEFT JOIN customers" in fix["proposed_code"] and "INNER JOIN" not in fix["proposed_code"]
        assert fix["original_code"] == original and fix["stage"] == "generated" and fix["version"] == 1
        assert "-INNER JOIN" in fix["diff"] and "+LEFT JOIN" in fix["diff"]
        assert Path(art["sql_file"]).read_text() == original  # proposal only


def test_rejects_files_outside_approved_dirs():
    with demo_env() as (tmp, art):
        out = CodeDebuggingAgent(approved_roots=[tmp / "elsewhere"]).run(_state(art))
        assert out["errors"] and "approved" in out["errors"][0]


def test_unsafe_llm_proposal_is_rejected():
    with demo_env() as (tmp, art):
        st = _state(art)
        st["root_cause"] = {"category": "other", "root_cause": "y"}
        llm = FakeLLM(CodeFix(proposed_code="SELECT 1; DROP TABLE sales", explanation="x"))
        out = CodeDebuggingAgent(approved_roots=[tmp], llm=llm).run(st)
        assert out["fix"] is None and out["status"] == "unsafe_fix_rejected"


def test_llm_used_when_no_rule_applies_and_on_retry():
    with demo_env() as (tmp, art):
        good = "SELECT s.transaction_id, s.customer_id, s.order_amount FROM sales s"
        st = _state(art)
        st["root_cause"] = {"category": "other", "root_cause": "y"}
        out = CodeDebuggingAgent(approved_roots=[tmp], llm=FakeLLM(CodeFix(proposed_code=good, explanation="e"))).run(st)
        assert out["fix"]["proposed_code"] == good and out["events"][-1]["llm_used"] is True
        st["fix"] = out["fix"]
        again = CodeDebuggingAgent(approved_roots=[tmp]).run(st)  # retry without LLM: no alternative
        assert again["fix"] is None and again["status"] == "no_fix_available"


def test_retry_increments_version():
    with demo_env() as (tmp, art):
        st = _state(art)
        st["fix"] = {"version": 2, "proposed_code": "SELECT 1"}
        llm = FakeLLM(CodeFix(proposed_code="SELECT s.transaction_id FROM sales s", explanation="e"))
        assert CodeDebuggingAgent(approved_roots=[tmp], llm=llm).run(st)["fix"]["version"] == 3
