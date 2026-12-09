"""Feature H: API/LLM errors, retries, tokens and tool calls are recorded per agent."""
from agents.log_investigation_agent import LogInvestigationAgent
from llm.base import LLMError, LLMProvider, LLMUsage
from tests.helpers import SQL_ERROR_LOG


class FailingLLM(LLMProvider):
    name = "failing"

    def __init__(self):
        super().__init__("failing")

    def _generate_text(self, prompt, system):
        raise LLMError("503 from provider")

    def _generate_structured(self, prompt, system, schema):
        raise LLMError("503 from provider")


def test_llm_failure_is_counted_and_agent_falls_back():
    out = LogInvestigationAgent(llm=FailingLLM()).run({"execution": {"status": "failed", "logs": SQL_ERROR_LOG}})
    final = out["events"][-1]
    assert final["status"] == "success"            # deterministic parsing still produced findings
    assert final["api_errors"] >= 1 and final["llm_used"] is False
    assert out["log_findings"]["error_category"] != "unknown"


def test_events_carry_all_observability_fields():
    final = LogInvestigationAgent().run({"execution": {"status": "failed", "logs": SQL_ERROR_LOG}})["events"][-1]
    for k in ("duration_ms", "tool_calls", "retries", "api_errors", "tokens_in", "tokens_out", "timestamp"):
        assert k in final


def test_agent_statistics_expose_api_errors_and_workflow_time():
    from fastapi.testclient import TestClient
    from backend.main import app
    with TestClient(app) as c:
        r = c.post("/api/auth/register", json={"email": "obs@x.io", "password": "password123"})
        if r.status_code == 409:
            r = c.post("/api/auth/login", json={"email": "obs@x.io", "password": "password123"})
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        stats = c.get("/api/agents", headers=h).json()
        assert all({"api_errors", "retries", "tool_calls", "success_rate", "avg_duration_ms"} <= set(a) for a in stats)
        assert "avg_workflow_seconds" in c.get("/api/analytics/metrics", headers=h).json()
