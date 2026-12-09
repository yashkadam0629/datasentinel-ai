"""Airflow client tested against a mocked Airflow REST API (no real Airflow needed)."""
import ast
import json
from pathlib import Path

import httpx
import pytest

from backend.config import Settings
from integrations.airflow_client import AirflowClient, AirflowError, AirflowUnavailableError, build_airflow_client
from agents.log_investigation_agent import LogInvestigationAgent

RUN = {"dag_id": "sales_pipeline", "dag_run_id": "manual__1", "state": "failed",
       "start_date": "2026-03-01T10:00:00+00:00", "end_date": "2026-03-01T10:05:30+00:00"}
TASKS = {"task_instances": [{"task_id": "extract_sales", "state": "success", "try_number": 1, "duration": 2.0},
                            {"task_id": "transform_sales", "state": "failed", "try_number": 1, "duration": 3.5},
                            {"task_id": "load_warehouse", "state": "upstream_failed", "try_number": 0}]}
LOG = ("[2026-03-01T10:00:05] ERROR - Task failed with exception\nTraceback (most recent call last):\n"
       "  File \"x.py\", line 1\nsqlite3.OperationalError: no such column: s.customer_idd\n"
       "[2026-03-01T10:00:06] INFO - Marking task as FAILED. dag_id=sales_pipeline, task_id=transform_sales")


def handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    assert request.headers["authorization"].startswith("Basic ")
    if p.endswith("/dags") and request.method == "GET":
        return httpx.Response(200, json={"dags": [{"dag_id": "sales_pipeline", "is_paused": False, "is_active": True,
                                                   "schedule_interval": {"value": "@daily"}, "tags": [{"name": "demo"}]}]})
    if p.endswith("/dags/sales_pipeline/dagRuns") and request.method == "GET":
        return httpx.Response(200, json={"dag_runs": [RUN]})
    if p.endswith("/dags/sales_pipeline/dagRuns") and request.method == "POST":
        return httpx.Response(200, json={**RUN, "dag_run_id": "manual__2", "state": "queued", "end_date": None})
    if p.endswith("/dagRuns/manual__1"):
        return httpx.Response(200, json=RUN)
    if p.endswith("/taskInstances"):
        return httpx.Response(200, json=TASKS)
    if p.endswith("/logs/1"):
        return httpx.Response(200, text=LOG)
    if p == "/health":
        return httpx.Response(200, json={"metadatabase": {"status": "healthy"}, "scheduler": {"status": "healthy"}})
    if "missing" in p:
        return httpx.Response(404, json={})
    return httpx.Response(403 if "forbidden" in p else 500, text="boom")


@pytest.fixture()
def client():
    return AirflowClient("http://airflow.test", "u", "p", transport=httpx.MockTransport(handler))


def test_lists_dags_runs_and_tasks(client):
    assert client.list_dags()[0] == {"dag_id": "sales_pipeline", "is_paused": False, "is_active": True,
                                     "schedule": "@daily", "tags": ["demo"]}
    run = client.list_dag_runs("sales_pipeline")[0]
    assert run["state"] == "failed" and run["duration_seconds"] == 330.0 and run["run_source"] == "airflow"
    assert [t["task_id"] for t in client.list_task_instances("sales_pipeline", "manual__1")][1] == "transform_sales"


def test_trigger_dag_run(client):
    assert client.trigger_dag_run("sales_pipeline", {"scenario": "x"})["state"] == "queued"


def test_execution_for_monitoring_collects_failed_task_logs_and_feeds_log_agent(client):
    ex = client.execution_for_monitoring("sales_pipeline", "manual__1", records_out=None)
    assert ex["run_source"] == "airflow" and ex["status"] == "failed" and ex["failed_task"] == "transform_sales"
    assert "no such column" in ex["logs"] and ex["duration_seconds"] == 330.0
    out = LogInvestigationAgent().run({"execution": ex})["log_findings"]
    assert out["error_category"] == "sql_error" and out["failed_task"] == "transform_sales"


def test_errors_are_mapped():
    t = httpx.MockTransport(handler)
    c = AirflowClient("http://airflow.test", "u", "p", transport=t)
    with pytest.raises(AirflowError, match="Not found"):
        c.get_dag_run("missing", "r")
    with pytest.raises(AirflowError, match="credentials"):
        c.get_dag_run("forbidden", "r")
    down = AirflowClient("http://airflow.test", "u", "p", transport=httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused"))))
    with pytest.raises(AirflowUnavailableError):
        down.list_dags()


def test_disabled_by_default_and_password_never_logged():
    with pytest.raises(AirflowUnavailableError, match="simulator"):
        build_airflow_client(Settings())
    assert "secret-pw" not in repr(Settings(airflow_password="secret-pw").public_summary())


def test_dag_files_are_valid_python_and_use_the_shared_pipeline_code():
    for name in ("sales_pipeline", "customer_pipeline"):
        src = (Path(__file__).resolve().parent.parent / "airflow" / "dags" / f"{name}.py").read_text()
        ast.parse(src)
        assert f"from pipelines.{name} import" in src and f'DAG("{name}"' in src


def test_health_endpoint(client):
    assert client.health()["scheduler"]["status"] == "healthy"
