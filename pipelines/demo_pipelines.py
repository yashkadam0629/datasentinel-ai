"""Definitions of the demo pipelines (seeded into the database in Phase 6) and their dependencies."""
DEMO_PIPELINES = [
    {"name": "customer_pipeline", "description": "Nightly refresh of the customers lookup table.",
     "source": "customers.csv", "destination": "customers (lookup table)", "airflow_dag_id": "customer_pipeline",
     "depends_on": []},
    {"name": "sales_pipeline", "description": "Daily sales enrichment (join sales with customers and products).",
     "source": "sales.csv", "destination": "sales_enriched", "airflow_dag_id": "sales_pipeline",
     "depends_on": ["customer_pipeline"]},
]
