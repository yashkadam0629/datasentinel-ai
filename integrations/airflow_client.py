"""Apache Airflow 2.x REST API client (stable API v1, basic auth).

This talks to a REAL Airflow instance. It is deliberately separate from the local simulator:
runs fetched here are labelled run_source="airflow" and the simulator never uses this module.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)
FAILED_STATES = {"failed", "upstream_failed"}


class AirflowError(Exception):
    """Airflow returned an error or could not be reached."""


class AirflowUnavailableError(AirflowError):
    """Airflow is not configured/enabled or not reachable."""


def _dt(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


class AirflowClient:
    def __init__(self, base_url: str, username: str, password: str, timeout: float = 15.0,
                 transport: Optional[httpx.BaseTransport] = None) -> None:
        self._http = httpx.Client(base_url=base_url.rstrip("/") + "/api/v1", auth=(username, password),
                                  timeout=timeout, transport=transport)

    # ------------------------------------------------------------------ low level
    def _request(self, method: str, path: str, **kw: Any) -> Any:
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise AirflowUnavailableError(f"Cannot reach Airflow: {exc}") from exc
        if r.status_code in (401, 403):
            raise AirflowError(f"Airflow rejected the credentials or permissions (HTTP {r.status_code})")
        if r.status_code == 404:
            raise AirflowError(f"Not found in Airflow: {path}")
        if r.status_code >= 400:
            raise AirflowError(f"Airflow error {r.status_code}: {r.text[:200]}")
        return r

    def _json(self, method: str, path: str, **kw: Any) -> Any:
        return self._request(method, path, **kw).json()

    # ------------------------------------------------------------------ API
    def health(self) -> dict[str, Any]:
        """Airflow's /health endpoint (it lives outside /api/v1)."""
        url = str(self._http.base_url).rstrip("/").removesuffix("/api/v1") + "/health"
        try:
            return self._http.get(url).json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AirflowUnavailableError(f"Cannot reach Airflow: {exc}") from exc

    def list_dags(self, limit: int = 100) -> list[dict[str, Any]]:
        data = self._json("GET", "/dags", params={"limit": limit})
        return [{"dag_id": d["dag_id"], "is_paused": d.get("is_paused"), "is_active": d.get("is_active"),
                 "schedule": (d.get("schedule_interval") or {}).get("value") if isinstance(d.get("schedule_interval"), dict)
                 else d.get("schedule_interval"), "tags": [t["name"] for t in d.get("tags", [])]}
                for d in data.get("dags", [])]

    def list_dag_runs(self, dag_id: str, limit: int = 20) -> list[dict[str, Any]]:
        data = self._json("GET", f"/dags/{dag_id}/dagRuns", params={"limit": limit, "order_by": "-execution_date"})
        return [self._run(r) for r in data.get("dag_runs", [])]

    def get_dag_run(self, dag_id: str, run_id: str) -> dict[str, Any]:
        return self._run(self._json("GET", f"/dags/{dag_id}/dagRuns/{run_id}"))

    def list_task_instances(self, dag_id: str, run_id: str) -> list[dict[str, Any]]:
        data = self._json("GET", f"/dags/{dag_id}/dagRuns/{run_id}/taskInstances")
        return [{"task_id": t["task_id"], "state": t.get("state"), "try_number": t.get("try_number"),
                 "duration_seconds": t.get("duration"), "start_date": t.get("start_date"), "end_date": t.get("end_date")}
                for t in data.get("task_instances", [])]

    def get_task_logs(self, dag_id: str, run_id: str, task_id: str, try_number: int = 1) -> str:
        r = self._request("GET", f"/dags/{dag_id}/dagRuns/{run_id}/taskInstances/{task_id}/logs/{try_number}",
                          headers={"Accept": "text/plain"})
        return r.text

    def trigger_dag_run(self, dag_id: str, conf: Optional[dict] = None) -> dict[str, Any]:
        """Start a DAG run. Needs Airflow permission; callers should require explicit user intent."""
        return self._run(self._json("POST", f"/dags/{dag_id}/dagRuns", json={"conf": conf or {}}))

    @staticmethod
    def _run(r: dict[str, Any]) -> dict[str, Any]:
        start, end = _dt(r.get("start_date")), _dt(r.get("end_date"))
        return {"dag_id": r["dag_id"], "run_id": r["dag_run_id"], "state": r.get("state"),
                "start_date": r.get("start_date"), "end_date": r.get("end_date"),
                "duration_seconds": (end - start).total_seconds() if start and end else None,
                "run_source": "airflow"}

    # ------------------------------------------------------------------ monitoring helper
    def execution_for_monitoring(self, dag_id: str, run_id: str, records_out: Optional[int] = None,
                                 quality_score: Optional[float] = None) -> dict[str, Any]:
        """Build the `execution` dict the monitoring workflow expects from a real DAG run.

        Airflow does not know record counts; pass them in (e.g. read from the task's XCom or the output file).
        Logs of FAILED tasks are collected so the Log Investigation Agent can analyse them.
        """
        run = self.get_dag_run(dag_id, run_id)
        tasks = self.list_task_instances(dag_id, run_id)
        failed = [t for t in tasks if t["state"] in FAILED_STATES]
        logs = ""
        for t in failed:
            if t["state"] == "failed":
                logs += self.get_task_logs(dag_id, run_id, t["task_id"], t.get("try_number") or 1) + "\n"
        status = {"success": "success", "failed": "failed"}.get(run["state"] or "", "running")
        return {"id": run_id, "pipeline_name": dag_id, "run_source": "airflow", "label": "Apache Airflow run",
                "status": status, "records_out": records_out, "quality_score": quality_score,
                "duration_seconds": run["duration_seconds"], "logs": logs,
                "failed_task": failed[0]["task_id"] if failed else None,
                "started_at": run["start_date"], "finished_at": run["end_date"]}


def build_airflow_client(settings: Any) -> AirflowClient:
    """Create a client from Settings, or raise AirflowUnavailableError if Airflow is disabled."""
    if not settings.airflow_enabled:
        raise AirflowUnavailableError("Airflow integration is disabled (AIRFLOW_ENABLED=false); the local simulator is used.")
    pw = settings.airflow_password.get_secret_value() if settings.airflow_password else ""
    return AirflowClient(settings.airflow_base_url, settings.airflow_username, pw)
