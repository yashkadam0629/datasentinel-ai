"""Great Expectations engine: it must agree with the pandas engine, and the whole workflow must work with it."""
from pathlib import Path

import pandas as pd
import pytest
from langgraph.checkpoint.memory import MemorySaver

from pipelines.pipeline_simulator import PipelineSimulator
from pipelines.sales_pipeline import SALES_RULES
from pipelines.scenarios import SCENARIOS
from rag.knowledge_base import build_knowledge_base
from services.fix_service import FixApplier
from services.monitoring_service import MonitoringService
from validation import quality_rules
from validation.quality_rules import get_engine, run_rules, set_engine

pytest.importorskip("great_expectations")
COUNT_DIFFERS = {"unique", "no_duplicate_rows"}   # GE counts every row in a duplicate group, pandas only the extra copies


@pytest.fixture(autouse=True)
def restore_engine():
    before = get_engine()
    yield
    set_engine(before)


def both(df, rules):
    return run_rules(df, rules, engine="pandas"), run_rules(df, rules, engine="great_expectations")


CASES = {
    "not_null ok": ({"x": [1, 2, 3]}, [{"type": "not_null", "column": "x"}]),
    "not_null with NaN": ({"x": [1, None, 3, 4]}, [{"type": "not_null", "column": "x"}]),
    "not_null tolerated": ({"x": [1, None, 3, 4]}, [{"type": "not_null", "column": "x", "max_null_pct": 30}]),
    "not_null blank strings": ({"x": ["a", " ", "", "b"]}, [{"type": "not_null", "column": "x"}]),
    "unique ok": ({"x": [1, 2, 3]}, [{"type": "unique", "column": "x"}]),
    "unique dup": ({"x": [1, 2, 2, 3]}, [{"type": "unique", "column": "x"}]),
    "unique ignores nulls": ({"x": [1, None, None, 3]}, [{"type": "unique", "column": "x"}]),
    "greater_than ok": ({"x": [1.0, 2.5]}, [{"type": "greater_than", "column": "x", "value": 0}]),
    "greater_than zero & negative": ({"x": [1, 0, -3, 5]}, [{"type": "greater_than", "column": "x", "value": 0}]),
    "greater_than ignores nulls": ({"x": [1, None, 5]}, [{"type": "greater_than", "column": "x", "value": 0}]),
    "between": ({"x": [1, 5, 11, -1]}, [{"type": "between", "column": "x", "min": 0, "max": 10}]),
    "email": ({"x": ["a@b.io", "nope", None, "c@d.com"]}, [{"type": "email", "column": "x"}]),
    "regex unanchored": ({"x": ["AB-12", "xAB-12", "AB-1"]}, [{"type": "regex", "column": "x", "pattern": r"AB-\d+"}]),
    "allowed_values": ({"x": ["a", "b", "z"]}, [{"type": "allowed_values", "column": "x", "values": ["a", "b"]}]),
    "required_columns": ({"x": [1], "y": [2]}, [{"type": "required_columns", "columns": ["x", "y"]}, {"type": "required_columns", "columns": ["x", "q"]}]),
    "row_count_min": ({"x": [1, 2, 3]}, [{"type": "row_count_min", "value": 3}, {"type": "row_count_min", "value": 10}]),
    "no_duplicate_rows": ({"x": [1, 1, 2], "y": [1, 1, 3]}, [{"type": "no_duplicate_rows"}]),
    "missing column": ({"x": [1]}, [{"type": "not_null", "column": "nope"}]),
    "dtype (pandas fallback)": ({"x": ["1", "2", "z"]}, [{"type": "dtype", "column": "x", "expected": "int"}]),
    "numeric rule on text (pandas fallback)": ({"x": ["1", "abc"]}, [{"type": "greater_than", "column": "x", "value": 0}]),
}


@pytest.mark.parametrize("name", list(CASES))
def test_engines_agree(name):
    data, rules = CASES[name]
    a, b = both(pd.DataFrame(data), rules)
    for ra, rb in zip(a, b):
        assert ra.passed == rb.passed, f"{name}: pandas={ra.detail!r} ge={rb.detail!r}"
        if ra.rule_type not in COUNT_DIFFERS:
            assert ra.failing_count == rb.failing_count, f"{name}: {ra.detail!r} vs {rb.detail!r}"


def test_results_are_labelled_with_the_engine_that_judged_them():
    df = pd.DataFrame({"x": [1, 2], "y": ["1", "z"]})
    res = run_rules(df, [{"type": "not_null", "column": "x"}, {"type": "dtype", "column": "y", "expected": "int"}], engine="great_expectations")
    assert res[0].detail.endswith("[great_expectations]") and res[1].detail.endswith("[pandas fallback]")


def test_input_dataframe_is_never_modified():
    df = pd.DataFrame({"x": ["a", " ", None]})
    before = df.copy(deep=True)
    run_rules(df, [{"type": "not_null", "column": "x"}], engine="great_expectations")
    pd.testing.assert_frame_equal(df, before)


def test_unknown_engine_and_default_switch():
    with pytest.raises(ValueError):
        set_engine("spark")
    set_engine("great_expectations")
    assert "[great_expectations]" in run_rules(pd.DataFrame({"x": [1]}), [{"type": "not_null", "column": "x"}])[0].detail
    set_engine("pandas")
    assert "[" not in run_rules(pd.DataFrame({"x": [1]}), [{"type": "not_null", "column": "x"}])[0].detail


@pytest.fixture()
def env(tmp_path):
    sim = PipelineSimulator(tmp_path / "ws", tmp_path / "data", n_sales=1200, task_timeout=0.7, baseline_runs=5)
    kb = build_knowledge_base(embedding_model="hashing", in_memory=True)
    svc = MonitoringService(sim, kb=kb, checkpointer=MemorySaver(),
                            applier=FixApplier([tmp_path / "ws"], tmp_path / "bk"), approved_roots=[tmp_path / "ws"])
    return sim, svc


@pytest.mark.parametrize("key", [k for k in SCENARIOS if k not in ("sql_error", "schema_mismatch", "pipeline_timeout")])
def test_real_scenario_outputs_get_the_same_verdicts_from_both_engines(env, key):
    sim, _ = env
    run = sim.run_scenario(key)
    out = pd.read_csv(run.artifacts["output_csv"])
    a, b = both(out, SALES_RULES + [{"type": "required_columns", "columns": ["transaction_id", "customer_id"]}])
    assert [r.passed for r in a] == [r.passed for r in b]


@pytest.mark.parametrize("key", list(SCENARIOS))
def test_full_workflow_with_great_expectations_matches_expected_outcomes(env, key):
    """The same expectations as the pandas run: detection, root cause and outcome for every scenario."""
    _, svc = env
    set_engine("great_expectations")
    sc = SCENARIOS[key]
    res = svc.run_scenario(key)
    w, st = res["workflow"], res["workflow"]["state"]
    assert ("awaiting_approval" if w["awaiting_decision"] else w["outcome"]) == sc.expected_outcome
    assert (st.get("anomaly") or {}).get("anomaly_type", "") == sc.expected_detection
    assert (st.get("root_cause") or {}).get("category", "") == sc.expected_root_cause
    if w["awaiting_decision"]:
        assert st["validation"]["passed"] is True
