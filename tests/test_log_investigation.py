from agents.log_investigation_agent import LogInvestigationAgent
from integrations.log_parser import parse_logs
from tests.helpers import HEALTHY_LOG, SQL_ERROR_LOG


def test_parses_sql_traceback_and_failed_task():
    p = parse_logs(SQL_ERROR_LOG)
    assert p.error_category == "sql_error" and p.failed_task == "transform_sales"
    assert "no such column" in p.error_message and "Traceback" in p.traceback
    assert p.timestamp is not None and p.confidence >= 0.9


def test_db_connection_has_priority_over_generic_errors():
    log = ("2026-03-01 10:00:00 ERROR - failed\nTraceback (most recent call last):\n  File \"x.py\", line 1\n"
           "psycopg2.OperationalError: could not connect to server: Connection refused")
    assert parse_logs(log).error_category == "db_connection"


def test_schema_and_timeout_categories():
    assert parse_logs("ERROR - KeyError: 'customer_id'").error_category == "schema_mismatch"
    assert parse_logs("ERROR - AirflowTaskTimeout: task timed out").error_category == "timeout"


def test_healthy_log_means_no_error_found():
    assert parse_logs(HEALTHY_LOG).error_category == "no_error_found"
    assert parse_logs("").error_category == "no_logs"


def test_agent_output_structure():
    out = LogInvestigationAgent().run({"execution": {"status": "failed", "logs": SQL_ERROR_LOG}})
    f = out["log_findings"]
    assert f["error_category"] == "sql_error" and f["failed_task"] == "transform_sales"
    assert f["llm_used"] is False and f["probable_explanation"]


def test_agent_silent_anomaly_explanation():
    out = LogInvestigationAgent().run({"execution": {"status": "success", "logs": HEALTHY_LOG}})
    assert out["log_findings"]["error_category"] == "no_error_found"
    assert "silent" in out["log_findings"]["probable_explanation"]


def test_multiline_sql_error_message_is_classified():
    log = ("[2026-03-01T10:00:05] ERROR - Task failed with exception\nTraceback (most recent call last):\n"
           "  File \"x.py\", line 1, in run\n    boom()\n"
           "SQLExecutionError: Execution failed on sql '-- Sales enrichment\nSELECT s.a\nFROM sales s':\n"
           "no such column: s.customer_idd\n"
           "[2026-03-01T10:00:06] INFO - Marking task as FAILED. dag_id=sales_pipeline, task_id=transform_sales")
    p = parse_logs(log)
    assert p.error_category == "sql_error" and "no such column: s.customer_idd" in p.error_message
    assert p.failed_task == "transform_sales"
