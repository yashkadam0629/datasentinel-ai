"""Seed the two demo pipelines and generate the TechNova demo data. Usage: python -m scripts.seed_demo_data"""
from backend.config import get_settings
from backend.container import build_container
from backend.logging_config import setup_logging
from database.database import SessionLocal, init_db
from services.pipeline_service import seed_demo_pipelines

if __name__ == "__main__":
    setup_logging()
    init_db()
    with SessionLocal() as db:
        pipes = seed_demo_pipelines(db)
    build_container(get_settings())  # deploys the canonical SQL + demo CSVs on first run
    print(f"Seeded {len(pipes)} pipelines: {', '.join(p.name for p in pipes)}")
