"""Runs the REAL sales pipeline code on REAL data supplied by a user (see pipelines/data_import.py).

Not a simulator: nothing is injected or generated. Every execution is labelled run_source="uploaded_data".
It has its own deployed SQL file (separate from the demo's), so a fix applied to your pipeline never touches the demo.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pipelines.data_import import ImportResult
from pipelines.pipeline_simulator import CANONICAL_SQL
from pipelines.sales_pipeline import OUTPUT_COLUMNS, SALES_RULES, run_sales_pipeline

HEADER = "[UPLOADED DATA] Real data supplied by a user. Not synthetic, not Airflow."
# History-free checks matter on a first upload; timing noise on real hardware is large, so duration rules are loose.
REAL_THRESHOLDS = {"quality_min_score": 95.0, "row_loss_max_pct": 5.0, "duration_increase_pct": 400.0,
                   "zscore_threshold": 4.0}
PIPELINE_NAME = "uploaded_sales_pipeline"


@dataclass
class RealRun:
    execution: dict[str, Any]
    artifacts: dict[str, Any]
    quality_rules: list[dict]
    notes: list[str] = field(default_factory=list)


class DataRunner:
    def __init__(self, workspace_dir: Path, data_dir: Path, task_timeout: float = 120.0) -> None:
        self.workspace, self.data_dir, self.task_timeout = Path(workspace_dir), Path(data_dir), task_timeout

    @property
    def sql_file(self) -> Path:
        return self.workspace / "uploaded_sales_transform.sql"

    def ensure_sql(self) -> Path:
        self.workspace.mkdir(parents=True, exist_ok=True)
        if not self.sql_file.exists():
            self.sql_file.write_text(CANONICAL_SQL.read_text())
        return self.sql_file

    def run(self, imported: ImportResult, *, filename: str) -> RealRun:
        sql = self.ensure_sql()
        run_dir = self.data_dir / "uploads" / f"run_{uuid.uuid4().hex[:10]}"
        run_dir.mkdir(parents=True, exist_ok=True)
        inputs = {}
        for name, df in (("sales", imported.sales), ("customers", imported.customers), ("products", imported.products)):
            p = run_dir / f"{name}.csv"
            df.to_csv(p, index=False)
            inputs[name] = str(p)
        execution = self._execute(run_dir, inputs, sql, filename)
        artifacts = {
            "source_csv": inputs["sales"], "output_csv": str(run_dir / "output.csv"), "sql_file": str(sql),
            "key_column": "customer_id", "lookup_csv": inputs["customers"], "lookup_key": "customer_id",
            "row_key": "transaction_id", "expected_output_rows": len(imported.sales), "expected_columns": OUTPUT_COLUMNS,
            "tables": dict(inputs), "run_inputs": inputs, "scenario": "uploaded", "run_source": "uploaded_data",
            "filename": filename, "task_timeout": self.task_timeout}
        return RealRun(execution, artifacts, SALES_RULES, imported.notes)

    def rerun(self, artifacts: dict[str, Any], execution: dict[str, Any]) -> dict[str, Any]:
        """Re-execute on the SAME uploaded data with the CURRENT deployed SQL (verifies an applied fix)."""
        run_dir = self.data_dir / "uploads" / f"rerun_{uuid.uuid4().hex[:10]}"
        run_dir.mkdir(parents=True, exist_ok=True)
        nxt = self._execute(run_dir, artifacts["run_inputs"], Path(artifacts["sql_file"]), artifacts.get("filename", "upload"))
        update = {"next_output_csv": str(run_dir / "output.csv")} if (run_dir / "output.csv").exists() else {}
        return {"next_execution": nxt, "artifacts_update": update}

    def _execute(self, run_dir: Path, inputs: dict, sql_file: Path, filename: str) -> dict[str, Any]:
        started = datetime.now(timezone.utc)
        res = run_sales_pipeline(sales_csv=inputs["sales"], customers_csv=inputs["customers"],
                                 products_csv=inputs["products"], sql_file=sql_file, output_csv=run_dir / "output.csv",
                                 rules=SALES_RULES, task_timeout=self.task_timeout, header=f"{HEADER} File: {filename}",
                                 dag_id=PIPELINE_NAME)
        return {"id": str(uuid.uuid4()), "pipeline_name": PIPELINE_NAME, "run_source": "uploaded_data",
                "label": f"REAL uploaded data: {filename}", "scenario": "uploaded", "status": res.status,
                "records_in": res.records_in, "records_out": res.records_out, "duration_seconds": res.duration_seconds,
                "quality_score": res.quality_score, "logs": res.logs, "failed_task": res.failed_task,
                "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat()}
