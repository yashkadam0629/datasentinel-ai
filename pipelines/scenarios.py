"""The eight demonstration scenarios and what the platform is EXPECTED to do with each."""
from __future__ import annotations

from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    description: str
    expected_detection: str      # anomaly type the monitor should raise ('' = none)
    expected_root_cause: str     # root-cause category ('' = none)
    expected_outcome: str        # healthy | awaiting_approval | escalated

    def to_dict(self) -> dict:
        return asdict(self)


SCENARIOS: dict[str, Scenario] = {s.key: s for s in [
    Scenario("normal", "Normal execution", "Clean data, correct LEFT JOIN transformation.", "", "", "healthy"),
    Scenario("record_drop_40", "Sales records drop by 40%",
             "The transformation uses an INNER JOIN and the customer lookup lacks many customers, silently dropping ~40% of sales.",
             "record_count_drop", "inner_join_row_loss", "awaiting_approval"),
    Scenario("missing_customer_ids", "Missing customer IDs",
             "About 8% of source sales rows arrive with no customer_id.", "data_quality_drop", "missing_key_values", "escalated"),
    Scenario("duplicate_transactions", "Duplicate transaction IDs",
             "About 3% of source rows are repeated (re-ingested), duplicating transaction_id.", "data_quality_drop", "duplicate_records", "escalated"),
    Scenario("sql_error", "SQL transformation error",
             "The deployed SQL references a misspelled column and the transform task fails.", "task_failure",
             "sql_transformation_error", "awaiting_approval"),
    Scenario("schema_mismatch", "Schema mismatch",
             "The source file arrives with 'customer_id' renamed to 'cust_id'.", "task_failure", "schema_mismatch", "escalated"),
    Scenario("pipeline_timeout", "Pipeline execution timeout",
             "The transformation contains a runaway recursive query and hits the task time limit.", "execution_timeout",
             "execution_timeout", "escalated"),
    Scenario("unexpected_nulls", "Unexpected null values",
             "About 15% of source rows have a NULL order_amount.", "data_quality_drop", "missing_key_values", "escalated"),
]}
