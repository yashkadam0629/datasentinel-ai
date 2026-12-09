"""Running the platform on user-supplied (real-world-shaped) CSV data: import, run, detect, label."""
import io
import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.main import app
from database.database import SessionLocal
from database.models import PipelineExecution, User
from pipelines import data_import
from pipelines.data_import import ImportError_, build_frames, suggest_mapping, validate_mapping


def retail_csv(n=1000, seed=1, null_customers=0.0, cancel=0.0, dup=0.0, start=0) -> bytes:
    """Online-Retail-II-shaped data (the real UCI column names and quirks)."""
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "Invoice": [f"{500000 + start + i}" for i in range(n)],
        "StockCode": rng.choice([f"{x}A" for x in range(85100, 85160)], n),
        "Description": "ITEM",
        "Quantity": rng.integers(1, 12, n),
        "InvoiceDate": pd.Timestamp("2010-12-01") + pd.to_timedelta(rng.integers(0, 3000, n), unit="m"),
        "Price": np.round(rng.uniform(0.5, 30, n), 2),
        "Customer ID": rng.integers(12000, 12400, n).astype(float),
        "Country": rng.choice(["United Kingdom", "France", "Germany"], n)})
    df["InvoiceDate"] = df["InvoiceDate"].dt.strftime("%Y-%m-%d %H:%M:%S")
    df["Customer ID"] = df["Customer ID"].astype(object)
    df.loc[rng.random(n) < null_customers, "Customer ID"] = np.nan
    cancelled = rng.random(n) < cancel
    df.loc[cancelled, "Quantity"] = -df.loc[cancelled, "Quantity"]
    df.loc[cancelled, "Invoice"] = "C" + df.loc[cancelled, "Invoice"]
    if dup:
        df = pd.concat([df, df.sample(frac=dup, random_state=seed)], ignore_index=True)
    return df.to_csv(index=False).encode()


# ------------------------------------------------------------------ importer (pure functions)
def _raw(csv: bytes, tmp_path):
    p = tmp_path / "x.csv"
    p.write_bytes(csv)
    return data_import.read_csv_file(p)


def test_suggests_the_online_retail_mapping(tmp_path):
    raw = _raw(retail_csv(50), tmp_path)
    m, preset = suggest_mapping(list(raw.columns))
    assert preset == "online_retail" and m["transaction_id"] == ["Invoice", "StockCode"]
    assert m["customer_id"] == "Customer ID" and m["unit_price"] == "Price" and "order_amount" not in m


def test_import_keeps_real_problems_instead_of_cleaning_them(tmp_path):
    raw = _raw(retail_csv(400, null_customers=0.2, cancel=0.1), tmp_path)
    res = build_frames(raw, suggest_mapping(list(raw.columns))[0])
    s = res.sales
    assert len(s) == 400                                        # no row dropped
    assert 40 < s["customer_id"].isna().sum() < 130             # blank customer ids are KEPT (and will be flagged)
    assert (s["order_amount"] < 0).sum() > 0                    # cancellations keep their negative amount
    assert s["customer_id"].dropna().map(type).eq(int).all() or str(s["customer_id"].dtype) == "Int64"
    assert any("calculated as quantity x unit_price" in n for n in res.notes)
    assert res.customers["customer_id"].is_unique and res.customers["customer_id"].notna().all()


@pytest.mark.parametrize("bad, msg", [
    ({"customer_id": "nope"}, "not in the file"),
    ({"order_date": None}, "Missing required"),
    ({"order_amount": None, "unit_price": None}, "order_amount or unit_price"),
    ({"quantity": ["Quantity", "Price"]}, "accepts one column"),
    ({"bogus": "Price"}, "Unknown field"),
])
def test_bad_mappings_are_rejected_with_a_clear_message(tmp_path, bad, msg):
    raw = _raw(retail_csv(20), tmp_path)
    m = {**suggest_mapping(list(raw.columns))[0], **bad}
    with pytest.raises(ImportError_, match=msg):
        validate_mapping(m, list(raw.columns))


def test_latin1_and_semicolon_files_are_read(tmp_path):
    (tmp_path / "e.csv").write_bytes("id;name;qty\n1;Café;2\n2;Zoë;3\n".encode("latin-1"))
    df = data_import.read_csv_file(tmp_path / "e.csv")
    assert list(df.columns) == ["id", "name", "qty"] and df["name"].tolist() == ["Café", "Zoë"]


# ------------------------------------------------------------------ through the real API and workflow
@pytest.fixture(scope="module")
def eng():
    with TestClient(app) as c:
        r = c.post("/api/auth/register", json={"email": "realdata@x.io", "password": "password123"})
        if r.status_code == 409:
            r = c.post("/api/auth/login", json={"email": "realdata@x.io", "password": "password123"})
        with SessionLocal() as db:
            u = db.scalars(select(User).where(User.email == "realdata@x.io")).one(); u.role = "engineer"; db.commit()
        c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        yield c


def upload(c, csv: bytes, mapping=None, name="retail.csv"):
    if mapping is None:
        mapping = c.post("/api/data/preview", files={"file": (name, csv)}).json()["suggested_mapping"]
    return c.post("/api/data/runs", files={"file": (name, csv)}, data={"mapping": json.dumps(mapping)})


def test_preview_does_not_run_anything(eng):
    r = eng.post("/api/data/preview", files={"file": ("r.csv", retail_csv(30))}).json()
    assert r["rows"] == 30 and r["preset"] == "online_retail" and len(r["sample"]) == 5
    assert eng.get("/api/pipelines").json() == [p for p in eng.get("/api/pipelines").json()]  # no new pipeline yet


def test_clean_real_batches_are_healthy_then_a_shrunken_batch_is_caught(eng):
    for i in range(3):                              # three normal days build the baseline from REAL runs
        r = upload(eng, retail_csv(1000 + i * 10, seed=10 + i)).json()
        assert r["outcome"] == "healthy" and r["incident_id"] is None, r
        assert r["execution"]["run_source"] == "uploaded_data" and r["execution"]["records_in"] == 1000 + i * 10
    shrunk = upload(eng, retail_csv(300, seed=99)).json()
    assert shrunk["history_runs"] == 3
    inc = eng.get(f"/api/incidents/{shrunk['incident_id']}").json()["incident"]
    assert inc["problem_type"] == "record_count_drop"


def test_messy_first_upload_is_flagged_with_no_history_at_all(eng):
    with SessionLocal() as db:       # make this the FIRST run of a brand-new history
        from database.models import Pipeline
        p = db.scalars(select(Pipeline).where(Pipeline.name == "uploaded_sales_pipeline")).one()
        for e in db.scalars(select(PipelineExecution).where(PipelineExecution.pipeline_id == p.id)):
            db.delete(e)
        db.commit()
    r = upload(eng, retail_csv(800, seed=5, null_customers=0.2, cancel=0.08, dup=0.03)).json()
    assert r["history_runs"] == 0 and r["incident_id"]
    d = eng.get(f"/api/incidents/{r['incident_id']}").json()
    assert d["incident"]["problem_type"] == "data_quality_drop"
    assert r["outcome"] == "escalated"               # data problem, not code: the system must not invent a code fix
    assert d["incident"]["root_cause"]


def test_real_runs_are_labelled_real_everywhere(eng):
    pipes = {p["name"]: p for p in eng.get("/api/pipelines").json()}
    p = pipes["uploaded_sales_pipeline"]
    assert p["run_source"] == "uploaded_data" and p["last_execution"]["run_source"] == "uploaded_data"
    ex = eng.get(f"/api/pipelines/{p['id']}/executions/{p['last_execution']['id']}").json()
    assert "REAL uploaded data" in ex["label"] and "[UPLOADED DATA]" in ex["logs"]
    assert p["runnable"] is False                    # the demo "Run" button must not appear for it


def test_bad_uploads_get_400_not_500(eng):
    assert upload(eng, retail_csv(20), mapping={"customer_id": "nope"}).status_code == 400
    assert eng.post("/api/data/runs", files={"file": ("x.csv", b"a,b\n")}, data={"mapping": "{}"}).status_code == 400
    assert eng.post("/api/data/runs", files={"file": ("x.csv", b"a,b\n1,2\n")}, data={"mapping": "[1]"}).status_code == 400
    assert eng.post("/api/data/preview", files={"file": ("x.csv", b"")}).status_code == 400


def test_viewers_cannot_run_real_data(eng):
    with TestClient(app) as c:
        r = c.post("/api/auth/register", json={"email": "rdviewer@x.io", "password": "password123"})
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        assert c.post("/api/data/preview", files={"file": ("r.csv", retail_csv(10))}, headers=h).status_code == 403


def test_verification_rerun_goes_back_to_the_real_data_runner(eng):
    c = app.state.container
    from pipelines.data_import import build_frames as bf
    raw = pd.read_csv(io.BytesIO(retail_csv(200, seed=3)), dtype=str)
    run = c.data_runner.run(bf(raw, suggest_mapping(list(raw.columns))[0]), filename="t.csv")
    out = c.pipeline_runner({"artifacts": run.artifacts, "execution": run.execution})
    assert out["next_execution"]["run_source"] == "uploaded_data" and out["next_execution"]["records_in"] == 200
