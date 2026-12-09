from agents.post_execution_agent import PostExecutionAgent
from tests.helpers import base_state, demo_env

GOOD = {"id": "e2", "status": "success", "records_out": 20, "duration_seconds": 10, "quality_score": 100}


def _state(art, nxt):
    st = base_state(art)
    st.update(fix={"stage": "applied", "version": 1}, anomalies=[{"anomaly_type": "record_count_drop"}])
    if nxt is not None:
        st["next_execution"] = nxt
    return st


def test_verified_only_after_healthy_next_execution():
    with demo_env() as (tmp, art):
        out = PostExecutionAgent().run(_state(art, GOOD))
        assert out["fix"]["stage"] == "verified" and out["status"] == "resolved"
        assert out["post_execution"]["anomaly_resolved"] and not out["post_execution"]["new_problems"]


def test_not_verified_when_anomaly_persists():
    with demo_env() as (tmp, art):
        out = PostExecutionAgent().run(_state(art, {**GOOD, "records_out": 14}))
        assert out["fix"]["stage"] == "applied" and out["status"] == "verification_failed"
        assert "rolling back" in out["post_execution"]["summary"]


def test_not_verified_when_no_next_execution_exists():
    with demo_env() as (tmp, art):
        out = PostExecutionAgent().run(_state(art, None))
        assert out["status"] == "awaiting_post_execution" and "fix" not in out
        assert "NOT verified" in out["post_execution"]["summary"]


def test_new_problem_detected_and_bad_output_data_blocks_verification():
    with demo_env() as (tmp, art):
        art["next_output_csv"] = art["output_csv"]  # still has 14 rows but let rules decide
        import pandas as pd
        df = pd.read_csv(art["output_csv"]); df.loc[0, "order_amount"] = -5
        df.to_csv(art["next_output_csv"], index=False)
        out = PostExecutionAgent().run(_state(art, GOOD))
        assert out["status"] == "verification_failed"
        assert any("order_amount" in c["name"] for c in out["post_execution"]["checks"] if not c["passed"])


def test_requires_applied_fix():
    st = {"fix": {"stage": "approved"}, "next_execution": GOOD}
    assert PostExecutionAgent().run(st)["errors"]
