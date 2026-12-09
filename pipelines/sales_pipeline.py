"""Sales pipeline logic: extract -> transform (SQL) -> quality checks -> load.

Used by BOTH the Airflow DAG (airflow/dags/sales_pipeline.py) and the local simulator, so the
same real Python/SQL code runs in both. Log lines mimic Airflow's format so the log parser works.
"""
from __future__ import annotations

import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from integrations.sql_executor import SQLSandbox, SQLTimeout
from validation.quality_rules import compute_score, run_rules

SALES_COLUMNS = ["transaction_id", "customer_id", "product_id", "quantity", "order_amount", "order_date", "region"]
OUTPUT_COLUMNS = SALES_COLUMNS + ["customer_name", "email", "product_name", "category"]
SALES_RULES = [
    {"type": "not_null", "column": "transaction_id", "critical": True},
    {"type": "unique", "column": "transaction_id", "critical": True},
    {"type": "not_null", "column": "customer_id", "critical": True},
    {"type": "not_null", "column": "order_amount", "critical": True},
    {"type": "greater_than", "column": "order_amount", "value": 0, "critical": True},
]


class SchemaMismatchError(Exception):
    """Source file columns differ from the expected schema."""


class PipelineTimeoutError(Exception):
    """A task exceeded its time limit."""


# ------------------------------------------------------------------ tasks
def extract_sales(sales_csv: str | Path) -> pd.DataFrame:
    df = pd.read_csv(sales_csv)
    missing = [c for c in SALES_COLUMNS if c not in df.columns]
    unexpected = [c for c in df.columns if c not in SALES_COLUMNS]
    if missing or unexpected:
        raise SchemaMismatchError(f"schema mismatch in {Path(sales_csv).name}: missing columns {missing}; "
                                  f"unexpected columns {unexpected}")
    return df


def transform_sales(sql_text: str, tables: dict[str, pd.DataFrame], timeout: float = 30.0) -> pd.DataFrame:
    try:
        return SQLSandbox(timeout_seconds=timeout).run(sql_text, tables)
    except SQLTimeout as exc:
        raise PipelineTimeoutError(f"Task transform_sales timed out after {timeout}s") from exc


def quality_checks(df: pd.DataFrame, rules: Optional[list[dict]] = None) -> float:
    return compute_score(run_rules(df, rules or SALES_RULES))


def load_output(df: pd.DataFrame, output_csv: str | Path) -> None:
    Path(output_csv).parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_csv, index=False)


# ------------------------------------------------------------------ full run
@dataclass
class PipelineResult:
    status: str                      # success | failed | timeout
    records_in: Optional[int] = None
    records_out: Optional[int] = None
    duration_seconds: float = 0.0
    quality_score: Optional[float] = None
    logs: str = ""
    failed_task: Optional[str] = None
    lines: list[str] = field(default_factory=list)


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def run_sales_pipeline(*, sales_csv, customers_csv, products_csv, sql_file, output_csv,
                       rules: Optional[list[dict]] = None, task_timeout: float = 30.0,
                       dag_id: str = "sales_pipeline", header: Optional[str] = None) -> PipelineResult:
    """Run all four tasks in order. Never raises: failures become a result with Airflow-style logs."""
    lines: list[str] = [f"[{_ts()}] INFO - {header}"] if header else []
    start, task = time.perf_counter(), "extract_sales"
    res = PipelineResult(status="success")
    try:
        lines.append(f"[{_ts()}] INFO - Starting task {task}")
        sales = extract_sales(sales_csv)
        customers, products = pd.read_csv(customers_csv), pd.read_csv(products_csv)
        res.records_in = len(sales)
        lines.append(f"[{_ts()}] INFO - Extracted {len(sales)} sales rows")

        task = "transform_sales"
        lines.append(f"[{_ts()}] INFO - Starting task {task}")
        out = transform_sales(Path(sql_file).read_text(),
                              {"sales": sales, "customers": customers, "products": products}, task_timeout)
        res.records_out = len(out)
        lines.append(f"[{_ts()}] INFO - Transformed to {len(out)} rows")

        task = "quality_checks"
        lines.append(f"[{_ts()}] INFO - Starting task {task}")
        res.quality_score = quality_checks(out, rules)
        lines.append(f"[{_ts()}] INFO - Data quality score {res.quality_score}")

        task = "load_warehouse"
        lines.append(f"[{_ts()}] INFO - Starting task {task}")
        load_output(out, output_csv)
        lines.append(f"[{_ts()}] INFO - Loaded {len(out)} rows to {Path(output_csv).name}")
    except Exception as exc:  # noqa: BLE001 - a pipeline failure is data, not a crash
        res.status = "timeout" if isinstance(exc, PipelineTimeoutError) else "failed"
        res.failed_task, res.records_out, res.quality_score = task, None, None
        lines += [f"[{_ts()}] ERROR - Task failed with exception", traceback.format_exc().rstrip(),
                  f"[{_ts()}] INFO - Marking task as FAILED. dag_id={dag_id}, task_id={task}"]
    res.duration_seconds = round(time.perf_counter() - start, 4)
    res.lines, res.logs = lines, "\n".join(lines)
    return res
