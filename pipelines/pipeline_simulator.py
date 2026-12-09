"""Local pipeline simulator (NOT Apache Airflow). Clearly separate from the Airflow integration.

It runs the REAL pipeline code (pipelines/sales_pipeline.py) against synthetic data with an
injected fault, then hands the resulting execution to the monitoring workflow. Every execution
is labelled run_source="simulator"; the baseline history is produced by really running the
pipeline several times on clean data (no invented numbers).
"""
from __future__ import annotations

import logging
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
import pandas as pd

from pipelines.demo_data import generate_demo_data, write_demo_data
from pipelines.sales_pipeline import OUTPUT_COLUMNS, SALES_RULES, run_sales_pipeline
from pipelines.scenarios import SCENARIOS
from validation.code_safety import BASE_DIR

logger = logging.getLogger(__name__)
CANONICAL_SQL = Path(__file__).resolve().parent / "sql" / "sales_transform.sql"
SIM_HEADER = "[SIMULATOR] Local pipeline simulator run (not Apache Airflow). Synthetic demonstration data."
# Millisecond-scale local timings are noisy, so relax the duration rules (large faults still trip them).
SIM_THRESHOLDS = {"duration_increase_pct": 400.0, "zscore_threshold": 50.0}


@dataclass
class SimulatedRun:
    pipeline_id: str
    scenario: str
    execution: dict[str, Any]
    artifacts: dict[str, Any]
    quality_rules: list[dict]
    thresholds: dict[str, Any]
    history: list[dict[str, Any]] = field(default_factory=list)


# ------------------------------------------------------------------ fault builders
def _runaway_sql(canonical: str) -> str:
    """A transform containing an unbounded recursive query: runs until the task time limit."""
    return ("WITH RECURSIVE runaway(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM runaway WHERE n < 2000000000)\n"
            + canonical.rstrip().rstrip(";") + "\nWHERE (SELECT MAX(n) FROM runaway) > 0\n")


def _drop_customers(sales: pd.DataFrame, customers: pd.DataFrame, share: float, rng) -> pd.DataFrame:
    """Remove customers from the lookup until ~`share` of sales rows have no match."""
    counts = sales["customer_id"].value_counts()
    removed, acc = set(), 0
    for cid in rng.permutation(counts.index.to_numpy()):
        if acc >= share * len(sales):
            break
        removed.add(cid)
        acc += int(counts[cid])
    return customers[~customers["customer_id"].isin(removed)]


def apply_fault(key: str, data: dict[str, pd.DataFrame], canonical_sql: str, seed: int) -> tuple[dict, str]:
    """Return (possibly corrupted data, SQL text to deploy) for a scenario."""
    rng = np.random.default_rng(seed)
    sales, customers = data["sales"].copy(), data["customers"].copy()
    sql = canonical_sql
    if key == "record_drop_40":
        customers = _drop_customers(sales, customers, 0.40, rng)
        sql = canonical_sql.replace("LEFT JOIN customers", "INNER JOIN customers")
    elif key == "missing_customer_ids":
        sales["customer_id"] = sales["customer_id"].astype("Int64")
        sales.loc[rng.choice(sales.index, int(0.08 * len(sales)), replace=False), "customer_id"] = pd.NA
    elif key == "duplicate_transactions":
        sales = pd.concat([sales, sales.sample(frac=0.03, random_state=seed)], ignore_index=True)
    elif key == "sql_error":
        sql = canonical_sql.replace("s.customer_id = c.customer_id", "s.customer_idd = c.customer_id")
    elif key == "schema_mismatch":
        sales = sales.rename(columns={"customer_id": "cust_id"})
    elif key == "pipeline_timeout":
        sql = _runaway_sql(canonical_sql)
    elif key == "unexpected_nulls":
        sales.loc[rng.choice(sales.index, int(0.15 * len(sales)), replace=False), "order_amount"] = np.nan
    elif key != "normal":
        raise ValueError(f"Unknown scenario: {key}")
    return {**data, "sales": sales, "customers": customers}, sql


class PipelineSimulator:
    def __init__(self, workspace_dir: Optional[Path] = None, data_dir: Optional[Path] = None, n_sales: int = 5000,
                 task_timeout: float = 2.0, baseline_runs: int = 7, seed: int = 7) -> None:
        self.workspace = Path(workspace_dir) if workspace_dir else BASE_DIR / "pipelines" / "workspace"
        self.data_dir = Path(data_dir) if data_dir else BASE_DIR / "data"
        self.n_sales, self.task_timeout, self.baseline_runs, self.seed = n_sales, task_timeout, baseline_runs, seed
        self._history: Optional[list[dict]] = None

    @property
    def sql_file(self) -> Path:
        return self.workspace / "sales_transform.sql"

    # ------------------------------------------------------------ public API
    def run_scenario(self, key: str) -> SimulatedRun:
        if key not in SCENARIOS:
            raise ValueError(f"Unknown scenario '{key}'. Available: {sorted(SCENARIOS)}")
        history = self.history()
        data, sql = apply_fault(key, generate_demo_data(self.n_sales, seed=self.seed), CANONICAL_SQL.read_text(), self.seed)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.sql_file.write_text(sql)  # the "deployed" transformation for this run
        run_dir = self._new_run_dir(key)
        inputs = self._write_inputs(run_dir, data)
        execution = self._execute(run_dir, inputs, key, self.sql_file)
        artifacts = {
            "source_csv": inputs["sales"], "output_csv": str(run_dir / "output.csv"), "sql_file": str(self.sql_file),
            "key_column": "customer_id", "lookup_csv": inputs["customers"], "lookup_key": "customer_id",
            "row_key": "transaction_id", "expected_output_rows": len(data["sales"]),
            "expected_columns": OUTPUT_COLUMNS, "tables": {k: inputs[k] for k in ("sales", "customers", "products")},
            "run_inputs": inputs, "scenario": key, "task_timeout": self.task_timeout}
        return SimulatedRun("sales_pipeline", key, execution, artifacts, SALES_RULES, dict(SIM_THRESHOLDS), history)

    def rerun(self, artifacts: dict[str, Any], execution: dict[str, Any]) -> dict[str, Any]:
        """Re-execute with the SAME inputs and the CURRENT deployed SQL (used to verify an applied fix)."""
        run_dir = self._new_run_dir(artifacts.get("scenario", "rerun"))
        nxt = self._execute(run_dir, artifacts["run_inputs"], artifacts.get("scenario"), Path(artifacts["sql_file"]))
        update = {"next_output_csv": str(run_dir / "output.csv")} if (run_dir / "output.csv").exists() else {}
        return {"next_execution": nxt, "artifacts_update": update}

    def as_pipeline_runner(self) -> Callable[[dict], dict]:
        """Adapter for WorkflowRunner(pipeline_runner=...)."""
        return lambda state: self.rerun(state["artifacts"], state["execution"])

    def history(self) -> list[dict[str, Any]]:
        """Baseline: really run the pipeline on clean data (size varies +/-4%) and record the results."""
        if self._history is None:
            rng, hist = np.random.default_rng(self.seed + 1), []
            for i in range(self.baseline_runs):
                n = int(self.n_sales * (1 + rng.uniform(-0.04, 0.04)))
                run_dir = self._new_run_dir(f"baseline_{i}")
                inputs = self._write_inputs(run_dir, generate_demo_data(n, seed=1000 + i))
                hist.append(self._execute(run_dir, inputs, "baseline", CANONICAL_SQL))
            self._history = hist
        return list(self._history)

    def reset_demo(self) -> None:
        """Restore the deployed SQL, delete all run data, regenerate the demo CSVs."""
        shutil.rmtree(self.data_dir / "runs", ignore_errors=True)
        self._history = None
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.sql_file.write_text(CANONICAL_SQL.read_text())
        write_demo_data(self.data_dir / "demo", n_sales=self.n_sales, seed=42)

    # ------------------------------------------------------------ internals
    def _new_run_dir(self, label: str) -> Path:
        d = self.data_dir / "runs" / f"{label}_{uuid.uuid4().hex[:8]}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _write_inputs(run_dir: Path, data: dict[str, pd.DataFrame]) -> dict[str, str]:
        paths = {}
        for name in ("sales", "customers", "products"):
            p = run_dir / f"{name}.csv"
            data[name].to_csv(p, index=False)
            paths[name] = str(p)
        return paths

    def _execute(self, run_dir: Path, inputs: dict, scenario: Optional[str], sql_file: Path) -> dict[str, Any]:
        started = datetime.now(timezone.utc)
        res = run_sales_pipeline(sales_csv=inputs["sales"], customers_csv=inputs["customers"],
                                 products_csv=inputs["products"], sql_file=sql_file, output_csv=run_dir / "output.csv",
                                 rules=SALES_RULES, task_timeout=self.task_timeout, header=SIM_HEADER)
        return {"id": str(uuid.uuid4()), "pipeline_name": "sales_pipeline", "run_source": "simulator",
                "label": "SIMULATED demo run (synthetic data, not Airflow)", "scenario": scenario,
                "status": res.status, "records_in": res.records_in, "records_out": res.records_out,
                "duration_seconds": res.duration_seconds, "quality_score": res.quality_score, "logs": res.logs,
                "failed_task": res.failed_task, "started_at": started.isoformat(),
                "finished_at": datetime.now(timezone.utc).isoformat()}
