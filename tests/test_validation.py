from agents.code_debugging_agent import CodeDebuggingAgent
from agents.validation_agent import ValidationAgent
from integrations.sql_executor import SQLExecutionError, SQLSandbox, find_inner_joins, validate_select_only
from tests.helpers import base_state, demo_env
from validation.code_safety import scan_code_safety

RC = {"category": "inner_join_row_loss", "root_cause": "x", "details": {"join_table": "customers"}, "confidence": 0.9}


def _with_fix(art, tmp, proposed=None, language=None):
    st = base_state(art)
    st["root_cause"] = RC
    fix = CodeDebuggingAgent(approved_roots=[tmp]).run(st)["fix"]
    if proposed is not None:
        fix["proposed_code"] = proposed
    if language:
        fix["language"] = language
    st["fix"] = fix
    return st


def _names(val, passed):
    return {c["name"] for c in val["checks"] if c["passed"] == passed}


def test_correct_fix_passes_with_real_before_after_numbers():
    with demo_env() as (tmp, art):
        out = ValidationAgent().run(_with_fix(art, tmp))
        v, fix = out["validation"], out["fix"]
        assert v["passed"] and not v["critical_failed"] and fix["stage"] == "validated"
        assert v["before_metrics"]["rows"] == 14 and v["after_metrics"]["rows"] == 20
        assert fix["what_if"]["current_output_rows"] == 14 and fix["what_if"]["proposed_output_rows"] == 20
        assert any("NULL" in r for r in fix["what_if"]["risks"])  # 6 unmatched rows get NULL customer_name
        assert fix["confidence"] > 0 and "not a guarantee" in v["confidence_breakdown"]["disclaimer"]


def test_fix_that_loses_rows_is_blocked():
    with demo_env() as (tmp, art):
        bad = BAD = ("SELECT s.transaction_id, s.customer_id, s.order_amount, c.customer_name FROM sales s "
                     "INNER JOIN customers c ON s.customer_id = c.customer_id WHERE s.order_amount > 25")
        out = ValidationAgent().run(_with_fix(art, tmp, bad))
        assert out["validation"]["critical_failed"] and out["status"] == "validation_failed"
        assert {"row_count_not_reduced", "no_keys_lost"} <= _names(out["validation"], False)
        assert out["fix"]["stage"] == "generated" and out["validation"]["confidence_breakdown"]["components"]["validation"] == 0


def test_sql_syntax_error_and_unsafe_code_block_fix():
    with demo_env() as (tmp, art):
        out = ValidationAgent().run(_with_fix(art, tmp, "SELECT nope FROM sales"))
        assert "sql_syntax" in _names(out["validation"], False)
        out = ValidationAgent().run(_with_fix(art, tmp, "SELECT 1; DROP TABLE sales"))
        assert "code_safety" in _names(out["validation"], False) and not out["validation"]["passed"]


def test_unsafe_python_blocked_without_running_anything():
    with demo_env() as (tmp, art):
        out = ValidationAgent().run(_with_fix(art, tmp, "import subprocess\nsubprocess.run(['ls'])", "python"))
        assert "code_safety" in _names(out["validation"], False) and not out["validation"]["passed"]


def test_default_deny_when_nothing_proves_success():
    from agents.shared_state import ValidationReport
    assert not ValidationReport().passed


def test_sql_sandbox_is_read_only_and_select_only():
    import pandas as pd
    tables = {"t": pd.DataFrame({"a": [1, 2]})}
    sb = SQLSandbox()
    assert len(sb.run("SELECT * FROM t", tables)) == 2
    for bad in ("DROP TABLE t", "SELECT 1; SELECT 2", "ATTACH DATABASE 'x.db' AS x", "PRAGMA table_info(t)"):
        try:
            sb.run(bad, tables)
            assert False, bad
        except SQLExecutionError:
            pass


def test_helpers_find_joins_and_scan_code():
    sql = "SELECT * FROM a JOIN b ON 1=1 LEFT JOIN c ON 1=1 INNER JOIN d ON 1=1"
    assert [j["table"] for j in find_inner_joins(sql)] == ["b", "d"]
    assert scan_code_safety("SELECT 'DROP' AS word FROM t -- DELETE", "sql") == []
    assert scan_code_safety("import os\neval('1')", "python")
    validate_select_only("WITH x AS (SELECT 1) SELECT * FROM x;")
