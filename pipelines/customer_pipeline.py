"""Customer pipeline logic: extract -> clean -> load. Refreshes the `customers` lookup table."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from validation.quality_rules import EMAIL_RE

CUSTOMER_COLUMNS = ["customer_id", "customer_name", "email", "city", "signup_date"]


def extract_customers(customers_csv: str | Path) -> pd.DataFrame:
    df = pd.read_csv(customers_csv)
    missing = [c for c in CUSTOMER_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"schema mismatch in {Path(customers_csv).name}: missing columns {missing}")
    return df


def clean_customers(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Deduplicate (keep the most recently signed-up row) and FLAG invalid emails; never delete for format."""
    before = len(df)
    out = df.sort_values("signup_date").drop_duplicates("customer_id", keep="last").sort_values("customer_id").copy()
    out["email_valid"] = out["email"].astype(str).str.match(EMAIL_RE)
    return out.reset_index(drop=True), {"rows_in": before, "rows_out": len(out),
                                        "duplicates_removed": before - len(out),
                                        "invalid_emails_flagged": int((~out["email_valid"]).sum())}


@dataclass
class CustomerResult:
    status: str
    records_out: int
    duration_seconds: float
    stats: dict


def run_customer_pipeline(customers_csv: str | Path, output_csv: str | Path) -> CustomerResult:
    start = time.perf_counter()
    cleaned, stats = clean_customers(extract_customers(customers_csv))
    Path(output_csv).parent.mkdir(parents=True, exist_ok=True)
    cleaned.to_csv(output_csv, index=False)
    return CustomerResult("success", len(cleaned), round(time.perf_counter() - start, 4), stats)
