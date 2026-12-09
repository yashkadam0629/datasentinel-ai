"""Synthetic TechNova Retail data. ALL DATA IS FAKE DEMONSTRATION DATA (no real people or company)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

DEMO_NOTICE = ("# Demonstration data\n\nEverything in this folder is SYNTHETIC data generated for the fictional "
               "company 'TechNova Retail'. It contains no real customers, emails or transactions.\n")


def generate_demo_data(n_sales: int = 5000, n_customers: int = 600, n_products: int = 60,
                       seed: int = 42) -> dict[str, pd.DataFrame]:
    """Return clean sales, customers, products and transactions frames (deterministic for a seed)."""
    rng = np.random.default_rng(seed)
    cities = ["Austin", "Berlin", "Chennai", "Dublin", "Lagos", "Lima", "Osaka", "Porto"]
    customers = pd.DataFrame({
        "customer_id": np.arange(1, n_customers + 1),
        "customer_name": [f"Customer {i:04d}" for i in range(1, n_customers + 1)],
        "email": [f"customer{i}@technova-demo.example" for i in range(1, n_customers + 1)],
        "city": rng.choice(cities, n_customers),
        "signup_date": pd.to_datetime("2024-01-01") + pd.to_timedelta(rng.integers(0, 700, n_customers), unit="D"),
    })
    products = pd.DataFrame({
        "product_id": np.arange(1, n_products + 1),
        "product_name": [f"Product {i:03d}" for i in range(1, n_products + 1)],
        "category": rng.choice(["Audio", "Laptops", "Phones", "Accessories", "Home"], n_products),
        "unit_price": np.round(rng.uniform(5, 500, n_products), 2),
    })
    pid = rng.choice(products["product_id"].to_numpy(), n_sales)
    qty = rng.integers(1, 6, n_sales)
    price = products.set_index("product_id").loc[pid, "unit_price"].to_numpy()
    sales = pd.DataFrame({
        "transaction_id": 100000 + np.arange(n_sales),
        "customer_id": rng.choice(customers["customer_id"].to_numpy(), n_sales),
        "product_id": pid, "quantity": qty, "order_amount": np.round(price * qty, 2),
        "order_date": (pd.Timestamp("2026-03-01") - pd.to_timedelta(rng.integers(0, 30, n_sales), unit="D")).strftime("%Y-%m-%d"),
        "region": rng.choice(["NA", "EU", "APAC", "LATAM"], n_sales),
    })
    transactions = pd.DataFrame({
        "transaction_id": sales["transaction_id"],
        "payment_method": rng.choice(["card", "wallet", "bank_transfer"], n_sales),
        "status": "settled", "processed_at": sales["order_date"],
    })
    return {"sales": sales, "customers": customers, "products": products, "transactions": transactions}


def write_demo_data(out_dir: str | Path, **kwargs) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, df in generate_demo_data(**kwargs).items():
        paths[name] = out / f"{name}.csv"
        df.to_csv(paths[name], index=False)
    (out / "README.md").write_text(DEMO_NOTICE)
    return paths
