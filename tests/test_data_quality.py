import pandas as pd

from agents.data_quality_agent import DataQualityAgent
from tests.helpers import base_state, demo_env
from validation.quality_rules import compute_score, run_rules


def test_rules_detect_common_problems():
    df = pd.DataFrame({"id": [1, 1, 3, None], "amt": [5, -1, 0, 9], "email": ["a@b.co", "bad", "x@y.org", None]})
    res = {r.name: r for r in run_rules(df, [
        {"type": "not_null", "column": "id", "critical": True}, {"type": "unique", "column": "id"},
        {"type": "greater_than", "column": "amt", "value": 0}, {"type": "email", "column": "email"},
        {"type": "required_columns", "columns": ["id", "missing_col"]}, {"type": "not_null", "column": "ghost"}])}
    assert not res["not_null:id"].passed and res["not_null:id"].failing_count == 1
    assert not res["unique:id"].passed and not res["greater_than:amt"].passed
    assert res["email:email"].failing_count == 1
    assert not res["required_columns:*"].passed
    assert "not found" in res["not_null:ghost"].detail


def test_score_weights_critical_rules():
    df = pd.DataFrame({"a": [1, None]})
    r = run_rules(df, [{"type": "not_null", "column": "a", "critical": True}, {"type": "unique", "column": "a"}])
    assert compute_score(r) == 25.0  # 1 of weight 4 passed


def test_agent_reports_row_loss_evidence_and_does_not_modify_data():
    with demo_env() as (tmp, art):
        before = (tmp / "output.csv").read_bytes()
        out = DataQualityAgent().run(base_state(art))
        rl = out["data_quality"]["row_loss"]
        assert rl["source_rows"] == 20 and rl["output_rows"] == 14 and rl["lost_rows"] == 6
        assert rl["lookup_missing_rows"] == 6 and rl["lookup_missing_keys"] == 3
        assert rl["lost_key_count"] == 3
        assert (tmp / "output.csv").read_bytes() == before


def test_agent_flags_null_keys_and_duplicates():
    with demo_env() as (tmp, art):
        df = pd.read_csv(art["output_csv"])
        df.loc[0, "transaction_id"] = None
        df = pd.concat([df, df.iloc[[1]]])
        df.to_csv(art["output_csv"], index=False)
        out = DataQualityAgent().run(base_state(art))["data_quality"]
        failed = {c["name"] for c in out["failed_checks"]}
        assert {"not_null:transaction_id", "unique:transaction_id"} <= failed
        assert out["score"] < 100 and out["recommendations"]


def test_missing_output_file_is_reported_as_error():
    out = DataQualityAgent().run({"artifacts": {}})
    assert out["errors"]
