"""Phase 1 tests: config safety, shared state, DB models, LLM abstraction."""
import pytest

from agents.shared_state import (CheckResult, ValidationReport, new_state)
from backend.config import Settings
from llm.base import LLMNotConfiguredError, NullProvider
from llm.factory import get_llm_provider


def test_public_summary_never_contains_keys():
    s = Settings(llm_provider="gemini", gemini_api_key="super-secret-123")
    summary = s.public_summary()
    assert summary["llm_api_key_configured"] is True
    assert "super-secret-123" not in str(summary)


def test_unconfigured_llm_returns_null_provider_that_fails_loudly():
    s = Settings(llm_provider="gemini", gemini_api_key=None)
    provider = get_llm_provider(s)
    assert isinstance(provider, NullProvider)
    with pytest.raises(LLMNotConfiguredError):
        provider.generate_text("hi")


def test_validation_report_denies_by_default():
    assert ValidationReport().passed is False
    assert ValidationReport().critical_failed is True


def test_validation_report_critical_failure_blocks():
    r = ValidationReport(checks=[CheckResult(name="row_count", passed=False, critical=True)]).recompute()
    assert r.passed is False and r.critical_failed is True


def test_validation_report_passes_when_critical_checks_pass():
    r = ValidationReport(checks=[CheckResult(name="a", passed=True, critical=True),
                                 CheckResult(name="b", passed=False, critical=False)]).recompute()
    assert r.passed is True


def test_new_state_defaults():
    st = new_state("p1", "e1", "i1", "w1", max_retries=3)
    assert st["retry_count"] == 0 and st["max_retries"] == 3 and st["events"] == []


def test_models_create_in_memory_sqlite():
    from sqlalchemy import create_engine, inspect
    from database.database import Base
    from database import models  # noqa: F401
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    tables = set(inspect(engine).get_table_names())
    assert {"users", "pipelines", "incidents", "anomalies", "generated_fixes",
            "validation_results", "approval_history", "documents",
            "post_execution_verifications", "agent_execution_logs",
            "root_cause_reports", "pipeline_executions"} <= tables
