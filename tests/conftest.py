"""Test configuration: point every path at a temp directory BEFORE the app modules are imported."""
import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="datasentinel-test-"))
for key, val in {
    "DATABASE_URL": f"sqlite:///{_TMP / 'test.db'}", "CHECKPOINT_DB": str(_TMP / "checkpoints.db"),
    "CHROMA_PERSIST_DIR": str(_TMP / "chroma"), "EMBEDDING_MODEL": "hashing", "WORKSPACE_DIR": str(_TMP / "workspace"),
    "DATA_DIR": str(_TMP / "data"), "DOCUMENTS_DIR": str(_TMP / "uploads"), "SECRET_KEY": "test-secret-key-for-unit-tests-only-0123456789",
    "LLM_PROVIDER": "none", "SIM_N_SALES": "1500", "RATE_LIMIT_AUTH_PER_MIN": "1000", "RATE_LIMIT_RUN_PER_MIN": "1000",
}.items():
    os.environ[key] = val

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _database():
    """Create the schema once so tests can use the database without starting the app."""
    from database.database import init_db
    init_db()
