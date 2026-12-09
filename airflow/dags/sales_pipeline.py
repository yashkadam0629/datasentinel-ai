"""Airflow DAG: sales pipeline. Runs the SAME task code as the local simulator (pipelines/sales_pipeline.py).

Mount the project at /opt/datasentinel and add it to PYTHONPATH in the Airflow container.
Data comes from /opt/datasentinel/data/demo (SYNTHETIC demonstration data).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from airflow import DAG
from airflow.operators.python import PythonOperator

from pipelines.demo_data import write_demo_data
from pipelines.sales_pipeline import extract_sales, load_output, quality_checks, transform_sales

import pandas as pd

ROOT = Path("/opt/datasentinel")
DATA, OUT = ROOT / "data" / "demo", ROOT / "data" / "airflow_out"
SQL = ROOT / "pipelines" / "sql" / "sales_transform.sql"


def generate_data() -> None:
    if not (DATA / "sales.csv").exists():
        write_demo_data(DATA)


def extract(**ctx) -> None:
    df = extract_sales(DATA / "sales.csv")
    ctx["ti"].xcom_push(key="records_in", value=len(df))


def transform(**ctx) -> None:
    tables = {n: pd.read_csv(DATA / f"{n}.csv") for n in ("sales", "customers", "products")}
    out = transform_sales(SQL.read_text(), tables, timeout=240)
    OUT.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT / "sales_transformed.csv", index=False)
    ctx["ti"].xcom_push(key="records_out", value=len(out))


def check_quality(**ctx) -> None:
    score = quality_checks(pd.read_csv(OUT / "sales_transformed.csv"))
    ctx["ti"].xcom_push(key="quality_score", value=score)


def load(**ctx) -> None:
    load_output(pd.read_csv(OUT / "sales_transformed.csv"), OUT / "sales_enriched.csv")


with DAG("sales_pipeline", start_date=datetime(2026, 1, 1), schedule="@daily", catchup=False,
         default_args={"retries": 0, "execution_timeout": timedelta(minutes=10)},
         tags=["datasentinel", "demo"]) as dag:
    t0 = PythonOperator(task_id="generate_data", python_callable=generate_data)
    t1 = PythonOperator(task_id="extract_sales", python_callable=extract)
    t2 = PythonOperator(task_id="transform_sales", python_callable=transform)
    t3 = PythonOperator(task_id="quality_checks", python_callable=check_quality)
    t4 = PythonOperator(task_id="load_warehouse", python_callable=load)
    t0 >> t1 >> t2 >> t3 >> t4
