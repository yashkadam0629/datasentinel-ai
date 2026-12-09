"""Airflow DAG: customer pipeline (refreshes the customers lookup table). Uses pipelines/customer_pipeline.py."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from airflow import DAG
from airflow.operators.python import PythonOperator

from pipelines.customer_pipeline import run_customer_pipeline
from pipelines.demo_data import write_demo_data

ROOT = Path("/opt/datasentinel")
DATA, OUT = ROOT / "data" / "demo", ROOT / "data" / "airflow_out"


def generate_data() -> None:
    if not (DATA / "customers.csv").exists():
        write_demo_data(DATA)


def refresh(**ctx) -> None:
    res = run_customer_pipeline(DATA / "customers.csv", OUT / "customers_clean.csv")
    ctx["ti"].xcom_push(key="records_out", value=res.records_out)


with DAG("customer_pipeline", start_date=datetime(2026, 1, 1), schedule="@daily", catchup=False,
         default_args={"retries": 0, "execution_timeout": timedelta(minutes=10)},
         tags=["datasentinel", "demo"]) as dag:
    gen = PythonOperator(task_id="generate_data", python_callable=generate_data)
    run = PythonOperator(task_id="refresh_customers", python_callable=refresh)
    gen >> run
