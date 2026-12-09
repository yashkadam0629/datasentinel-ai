"""Create all database tables. Usage: python -m scripts.initialize_db"""
from backend.logging_config import setup_logging
from database.database import init_db

if __name__ == "__main__":
    setup_logging()
    init_db()
    print("Database initialised.")
