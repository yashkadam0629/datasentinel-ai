"""Turn a user-supplied CSV (any column names) into the sales/customers/products tables the pipeline expects.

Design rules (important for honest monitoring of REAL data):
  * Nothing is cleaned, imputed or dropped. Missing ids, negative quantities, duplicate rows etc. are kept
    exactly as they are, because finding them is the monitor's job.
  * The customers and products lookup tables are DERIVED from the same file (distinct ids, plus name/email/
    category only when you map those columns). Nothing is invented.
  * Every unusual thing the importer does is reported back in `notes`.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

import pandas as pd

MAX_ROWS = 1_100_000   # fits the UCI Online Retail II file (~1.07M rows); needs roughly 2 GB RAM at this size
MAX_BYTES = 100 * 1024 * 1024
REQUIRED = ["transaction_id", "customer_id", "product_id", "quantity", "order_date"]
OPTIONAL = ["order_amount", "unit_price", "region", "customer_name", "email", "product_name", "category"]
FIELDS = REQUIRED + OPTIONAL
FIELD_HELP = {
    "transaction_id": "Unique id of one sale line. Pick several columns to combine them (e.g. invoice + product).",
    "customer_id": "Customer identifier (blank values are kept and reported as data-quality problems).",
    "product_id": "Product identifier / SKU.",
    "quantity": "Units sold.",
    "order_date": "Date or timestamp of the sale.",
    "order_amount": "Total value of the line. If you do not have it, map unit_price instead.",
    "unit_price": "Price per unit; used as quantity x price when order_amount is not mapped.",
    "region": "Optional region/country (filled with 'unknown' when not mapped).",
    "customer_name": "Optional, copied into the customers lookup.",
    "email": "Optional, copied into the customers lookup.",
    "product_name": "Optional, copied into the products lookup.",
    "category": "Optional, copied into the products lookup.",
}

Mapping = dict[str, Union[str, list[str], None]]


class ImportError_(ValueError):
    """The file or mapping cannot be used (message is safe to show to the user)."""


@dataclass
class ImportResult:
    sales: pd.DataFrame
    customers: pd.DataFrame
    products: pd.DataFrame
    notes: list[str] = field(default_factory=list)


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


_SYNONYMS = {
    "transaction_id": ["invoice", "invoiceno", "invoicenumber", "transactionid", "orderid", "order", "id"],
    "customer_id": ["customerid", "custid", "customer", "userid", "clientid"],
    "product_id": ["stockcode", "productid", "sku", "itemid", "product"],
    "quantity": ["quantity", "qty", "units"],
    "unit_price": ["price", "unitprice", "priceperunit"],
    "order_amount": ["orderamount", "amount", "total", "totalprice", "revenue", "sales", "linetotal"],
    "order_date": ["invoicedate", "orderdate", "date", "timestamp", "datetime", "purchasedate"],
    "region": ["country", "region", "state", "market"],
    "customer_name": ["customername", "name"],
    "email": ["email", "emailaddress"],
    "product_name": ["description", "productname", "itemname"],
    "category": ["category", "productcategory"],
}


def read_csv_file(path: Union[str, Path], nrows: Optional[int] = None) -> pd.DataFrame:
    p = Path(path)
    if p.stat().st_size > MAX_BYTES:
        raise ImportError_(f"File is larger than {MAX_BYTES // (1024 * 1024)} MB")
    last: Optional[Exception] = None
    for enc in ("utf-8-sig", "latin-1"):          # many real exports are not UTF-8
        try:
            df = pd.read_csv(p, nrows=nrows if nrows else MAX_ROWS + 1, dtype=str, keep_default_na=False,
                             na_values=[""], encoding=enc, sep=None, engine="python")
            break
        except (UnicodeDecodeError, pd.errors.ParserError, pd.errors.EmptyDataError, csv.Error) as exc:
            last = exc
    else:
        raise ImportError_(f"Could not read the file as CSV: {last}")
    if nrows is None and len(df) > MAX_ROWS:
        raise ImportError_(f"File has more than {MAX_ROWS:,} rows. Upload a smaller batch (this is a local demo platform).")
    if df.empty or len(df.columns) < 2:
        raise ImportError_("The file has no data rows or fewer than two columns")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def suggest_mapping(columns: list[str]) -> tuple[Mapping, Optional[str]]:
    """Guess a mapping from column names. Returns (mapping, preset_name or None)."""
    by_norm = {_norm(c): c for c in columns}
    mapping: Mapping = {}
    for fld, names in _SYNONYMS.items():
        for n in names:
            if n in by_norm:
                mapping[fld] = by_norm[n]
                break
    preset = None
    inv, sku = mapping.get("transaction_id"), mapping.get("product_id")
    if inv and sku and _norm(inv).startswith("invoice"):
        mapping["transaction_id"] = [inv, sku]     # an invoice has many lines; invoice+product identifies a line
        preset = "online_retail"
    if "order_amount" in mapping and "unit_price" in mapping:
        mapping.pop("order_amount")
    return mapping, preset


def _cols(v) -> list[str]:
    if v is None or v == "" or v == []:
        return []
    return [v] if isinstance(v, str) else list(v)


def validate_mapping(mapping: Mapping, columns: list[str]) -> Mapping:
    clean: Mapping = {}
    for k, v in mapping.items():
        if k not in FIELDS:
            raise ImportError_(f"Unknown field '{k}'")
        cs = _cols(v)
        bad = [c for c in cs if c not in columns]
        if bad:
            raise ImportError_(f"Column(s) {bad} for '{k}' are not in the file")
        if k != "transaction_id" and len(cs) > 1:
            raise ImportError_(f"'{k}' accepts one column; only transaction_id can combine several")
        if cs:
            clean[k] = cs if k == "transaction_id" else cs[0]
    missing = [f for f in REQUIRED if f not in clean]
    if missing:
        raise ImportError_(f"Missing required mapping for: {', '.join(missing)}")
    if "order_amount" not in clean and "unit_price" not in clean:
        raise ImportError_("Map either order_amount or unit_price")
    return clean


def _id_series(s: pd.Series) -> pd.Series:
    """Blank -> NA. Integer-looking ids become integers (so '17850.0' and '17850' are the same customer)."""
    s = s.astype("string").str.strip()
    s = s.mask(s == "")
    num = pd.to_numeric(s, errors="coerce")
    if s.notna().any() and (num.notna() == s.notna()).all() and ((num.dropna() % 1) == 0).all():
        return num.astype("Int64")
    return s


def build_frames(raw: pd.DataFrame, mapping: Mapping) -> ImportResult:
    mapping = validate_mapping(mapping, list(raw.columns))
    notes: list[str] = []
    n = len(raw)

    tid_cols = _cols(mapping["transaction_id"])
    tid = raw[tid_cols[0]].astype("string").str.strip()
    for extra in tid_cols[1:]:
        tid = tid + "-" + raw[extra].astype("string").str.strip()
    quantity = pd.to_numeric(raw[mapping["quantity"]], errors="coerce")
    if quantity.isna().sum() > raw[mapping["quantity"]].isna().sum():
        notes.append(f"{int(quantity.isna().sum() - raw[mapping['quantity']].isna().sum())} quantity value(s) were not numeric and became empty")
    if "order_amount" in mapping:
        amount = pd.to_numeric(raw[mapping["order_amount"]], errors="coerce")
    else:
        price = pd.to_numeric(raw[mapping["unit_price"]], errors="coerce")
        amount = (quantity * price).round(2)
        notes.append("order_amount was calculated as quantity x unit_price")
    dates = pd.to_datetime(raw[mapping["order_date"]], errors="coerce")
    if dates.isna().sum() > raw[mapping["order_date"]].isna().sum():
        notes.append(f"{int(dates.isna().sum() - raw[mapping['order_date']].isna().sum())} date value(s) could not be parsed and became empty")

    sales = pd.DataFrame({
        "transaction_id": tid, "customer_id": _id_series(raw[mapping["customer_id"]]),
        "product_id": _id_series(raw[mapping["product_id"]]), "quantity": quantity, "order_amount": amount,
        "order_date": dates.dt.strftime("%Y-%m-%d"),
        "region": raw[mapping["region"]].astype("string").str.strip() if "region" in mapping else "unknown"})
    if "region" not in mapping:
        notes.append("No region column mapped: region is 'unknown' for every row")

    def lookup(key: str, extras: dict[str, str]) -> pd.DataFrame:
        base = pd.DataFrame({key: sales[key]})
        for out, fld in extras.items():
            base[out] = raw[mapping[fld]].astype("string").str.strip() if fld in mapping else pd.NA
        base = base[base[key].notna()].drop_duplicates(subset=key, keep="first").reset_index(drop=True)
        return base

    customers = lookup("customer_id", {"customer_name": "customer_name", "email": "email"})
    products = lookup("product_id", {"product_name": "product_name", "category": "category"})
    notes.append(f"Derived lookups from the file: {len(customers):,} distinct customers, {len(products):,} distinct products")
    if n != len(sales):  # pragma: no cover - defensive
        raise ImportError_("Row count changed during import")
    return ImportResult(sales, customers, products, notes)
