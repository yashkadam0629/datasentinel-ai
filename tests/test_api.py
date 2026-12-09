"""End-to-end API tests against the real app, DB, LangGraph workflow, simulator and vector store."""
import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.security import auth_limiter


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _hdr(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def tokens(client):
    out = {}
    r = client.post("/api/auth/register", json={"email": "admin@x.io", "password": "password123", "full_name": "Admin"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"  # first account bootstraps as admin
    out["admin"] = r.json()["access_token"]
    for role in ("engineer", "viewer"):
        r = client.post("/api/auth/register", json={"email": f"{role}@x.io", "password": "password123"})
        assert r.json()["user"]["role"] == "viewer"
        out[role] = r.json()["access_token"]
        if role == "engineer":
            uid = r.json()["user"]["id"]
            assert client.patch(f"/api/users/{uid}/role", json={"role": "engineer"}, headers=_hdr(out["admin"])).status_code == 200
    return out


def _sales_id(client, tok):
    return next(p["id"] for p in client.get("/api/pipelines", headers=_hdr(tok)).json() if p["name"] == "sales_pipeline")


# ------------------------------------------------------------------ auth
def test_requires_auth(client):
    assert client.get("/api/pipelines").status_code == 401
    assert client.get("/api/pipelines", headers=_hdr("garbage")).status_code == 401


def test_login(client, tokens):
    assert client.post("/api/auth/login", json={"email": "admin@x.io", "password": "wrong-password"}).status_code == 401
    r = client.post("/api/auth/login", json={"email": "admin@x.io", "password": "password123"})
    assert r.status_code == 200 and r.json()["token_type"] == "bearer"
    assert client.get("/api/auth/me", headers=_hdr(r.json()["access_token"])).json()["email"] == "admin@x.io"


def test_validation_rejects_bad_input(client):
    assert client.post("/api/auth/register", json={"email": "nope", "password": "password123"}).status_code == 422
    assert client.post("/api/auth/register", json={"email": "a@b.io", "password": "short"}).status_code == 422
    assert client.post("/api/auth/register", json={"email": "admin@x.io", "password": "password123"}).status_code == 409


def test_roles_enforced(client, tokens):
    pid = _sales_id(client, tokens["viewer"])
    assert client.post(f"/api/pipelines/{pid}/run", json={"scenario": "normal"}, headers=_hdr(tokens["viewer"])).status_code == 403
    assert client.post("/api/demo/reset", headers=_hdr(tokens["engineer"])).status_code == 403
    assert client.get("/api/users", headers=_hdr(tokens["engineer"])).status_code == 403
    assert client.get("/api/users", headers=_hdr(tokens["admin"])).status_code == 200


def test_rate_limit(client):
    from backend.config import get_settings
    s = get_settings()
    old = s.rate_limit_auth_per_min
    object.__setattr__(s, "rate_limit_auth_per_min", 3)
    auth_limiter.reset()
    try:
        codes = [client.post("/api/auth/login", json={"email": "a@b.io", "password": "xxxxxxxx"}).status_code for _ in range(5)]
    finally:
        object.__setattr__(s, "rate_limit_auth_per_min", old)
        auth_limiter.reset()
    assert 429 in codes and codes[0] == 401


def test_health_and_settings_hide_secrets(client):
    h = client.get("/api/health").json()
    assert h["database"] is True and h["vector_store"] is True
    st = client.get("/api/settings/status").json()
    assert "api_key" not in str(st).lower().replace("api_key_configured", "")


# ------------------------------------------------------------------ pipelines + scenarios
def test_seeded_pipelines_and_dependencies(client, tokens):
    pipes = client.get("/api/pipelines", headers=_hdr(tokens["viewer"])).json()
    assert {p["name"] for p in pipes} >= {"sales_pipeline", "customer_pipeline"}
    g = client.get("/api/pipelines/dependencies", headers=_hdr(tokens["viewer"])).json()
    assert g["edges"] and len(g["nodes"]) >= 2


def test_normal_run_no_incident_and_labelled_simulator(client, tokens):
    pid = _sales_id(client, tokens["engineer"])
    r = client.post("/api/demo/scenarios/normal/run", headers=_hdr(tokens["engineer"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["incident_id"] is None and body["outcome"] == "healthy"
    assert body["execution"]["run_source"] == "simulator"
    ex = client.get(f"/api/pipelines/{pid}", headers=_hdr(tokens["viewer"])).json()["executions"]
    assert all(e["run_source"] == "simulator" for e in ex)


def test_unknown_scenario_and_invalid_pipeline(client, tokens):
    assert client.post("/api/demo/scenarios/bogus/run", headers=_hdr(tokens["engineer"])).status_code == 404
    assert client.post("/api/pipelines/nope/run", json={"scenario": "normal"}, headers=_hdr(tokens["engineer"])).status_code == 404


def test_record_drop_full_lifecycle(client, tokens):
    eng, viewer = _hdr(tokens["engineer"]), _hdr(tokens["viewer"])
    r = client.post("/api/demo/scenarios/record_drop_40/run", headers=eng).json()
    assert r["outcome"] == "awaiting_approval" and r["incident_id"]
    iid = r["incident_id"]
    d = client.get(f"/api/incidents/{iid}", headers=viewer).json()
    assert d["incident"]["status"] == "awaiting_approval"
    assert d["root_cause"]["category"] == "inner_join_row_loss"
    assert d["anomalies"] and d["timeline"]
    fix = d["fixes"][0]
    assert fix["can_approve"] and fix["validation"]["passed"] and "LEFT JOIN" in fix["proposed_code"].upper()
    assert any(i["incident_id"] == iid for i in client.get("/api/fixes/pending", headers=viewer).json())
    # viewer cannot approve
    assert client.post(f"/api/fixes/{fix['id']}/approve", json={}, headers=viewer).status_code == 403
    # stale version is rejected
    assert client.post(f"/api/fixes/{fix['id']}/approve", json={"fix_version": 99}, headers=eng).status_code == 409
    # approve -> applied -> real re-run -> verified -> resolved
    ok = client.post(f"/api/fixes/{fix['id']}/approve", json={"reason": "reviewed diff"}, headers=eng)
    assert ok.status_code == 200, ok.text
    done = ok.json()
    assert done["incident"]["status"] == "resolved" and done["incident"]["resolved_at"]
    f = done["fixes"][0]
    assert f["stage"] == "verified" and f["post_execution"]["anomaly_resolved"] is True
    assert f["approvals"][0]["decision"] == "approve" and f["approvals"][0]["user"] == "engineer@x.io"
    # a second approval is refused
    assert client.post(f"/api/fixes/{fix['id']}/approve", json={}, headers=eng).status_code in (404, 409)
    # reports
    rep = client.get(f"/api/incidents/{iid}/report", headers=viewer).json()
    assert rep["resolution"]["resolved"] and rep["fix"]["stage"] == "verified" and rep["approvals"]
    assert client.get(f"/api/incidents/{iid}/report?format=csv", headers=viewer).text.startswith("section,field,value")
    pdf = client.get(f"/api/incidents/{iid}/report?format=pdf", headers=viewer)
    assert pdf.content[:5] == b"%PDF-" and pdf.headers["content-type"] == "application/pdf"
    # rollback restores the original SQL and marks the fix rolled back
    rb = client.post(f"/api/incidents/{iid}/rollback", headers=eng)
    assert rb.status_code == 200
    assert client.get(f"/api/incidents/{iid}", headers=viewer).json()["fixes"][0]["stage"] == "rolled_back"
    client.post("/api/demo/reset", headers=_hdr(tokens["admin"]))


def test_reject_leaves_pipeline_unresolved(client, tokens):
    eng, viewer = _hdr(tokens["engineer"]), _hdr(tokens["viewer"])
    iid = client.post("/api/demo/scenarios/sql_error/run", headers=eng).json()["incident_id"]
    fix = client.get(f"/api/incidents/{iid}", headers=viewer).json()["fixes"][0]
    r = client.post(f"/api/fixes/{fix['id']}/reject", json={"reason": "not convinced"}, headers=eng)
    assert r.status_code == 200
    assert r.json()["incident"]["status"] != "resolved"
    assert r.json()["fixes"][0]["approvals"][0]["decision"] == "reject"
    client.post("/api/demo/reset", headers=_hdr(tokens["admin"]))


def test_unfixable_scenario_escalates_with_reason(client, tokens):
    eng, viewer = _hdr(tokens["engineer"]), _hdr(tokens["viewer"])
    r = client.post("/api/demo/scenarios/duplicate_transactions/run", headers=eng).json()
    assert r["outcome"] == "escalated"
    d = client.get(f"/api/incidents/{r['incident_id']}", headers=viewer).json()
    assert d["incident"]["status"] == "escalated" and d["escalation_reason"]
    assert d["root_cause"]["category"] == "duplicate_records"
    assert not any(f["can_approve"] for f in d["fixes"])
    client.post("/api/demo/reset", headers=_hdr(tokens["admin"]))


def test_dashboard_and_analytics_come_from_data(client, tokens):
    viewer = _hdr(tokens["viewer"])
    eng = _hdr(tokens["engineer"])
    client.post("/api/demo/scenarios/missing_customer_ids/run", headers=eng)
    o = client.get("/api/dashboard/overview", headers=viewer).json()
    assert o["total_pipelines"] >= 2 and o["active_incidents"] >= 1 and o["record_volume_trend"]
    m = client.get("/api/analytics/metrics", headers=viewer).json()
    assert any(a["agent"] == "pipeline_monitor" and a["runs"] > 0 for a in m["agents"])
    assert m["error_types"]
    n = client.get("/api/notifications", headers=viewer).json()
    assert isinstance(n, list)
    client.post("/api/demo/reset", headers=_hdr(tokens["admin"]))
    o2 = client.get("/api/dashboard/overview", headers=viewer).json()
    assert o2["active_incidents"] == 0


def test_thresholds_validation(client, tokens):
    eng = _hdr(tokens["engineer"])
    pid = _sales_id(client, tokens["engineer"])
    assert client.patch(f"/api/pipelines/{pid}/thresholds", json={"thresholds": {"bogus": 1}}, headers=eng).status_code == 422
    assert client.patch(f"/api/pipelines/{pid}/thresholds", json={"thresholds": {"record_drop_high_pct": -5}}, headers=eng).status_code == 422
    ok = client.patch(f"/api/pipelines/{pid}/thresholds", json={"thresholds": {"record_drop_high_pct": 30}}, headers=eng)
    assert ok.status_code == 200 and ok.json()["thresholds"]["record_drop_high_pct"] == 30
    client.patch(f"/api/pipelines/{pid}/thresholds", json={"thresholds": {}}, headers=eng)


def test_create_pipeline_not_runnable(client, tokens):
    eng = _hdr(tokens["engineer"])
    r = client.post("/api/pipelines", json={"name": "inventory_sync", "airflow_dag_id": "inventory_dag"}, headers=eng)
    assert r.status_code == 201 and r.json()["run_source"] == "airflow" and r.json()["runnable"] is False
    run = client.post(f"/api/pipelines/{r.json()['id']}/run", json={"scenario": "normal"}, headers=eng)
    assert run.status_code == 400 and "no runnable implementation" in run.json()["detail"]
    assert client.post("/api/pipelines", json={"name": "inventory_sync"}, headers=eng).status_code == 409
    assert client.post("/api/pipelines", json={"name": "bad name!"}, headers=eng).status_code == 422


# ------------------------------------------------------------------ knowledge base
def test_documents_upload_search_delete(client, tokens):
    eng, viewer = _hdr(tokens["engineer"]), _hdr(tokens["viewer"])
    text = b"# Join runbook\n\nWhen sales row counts drop after the transform, check whether an INNER JOIN on customers removes unmatched rows. Use a LEFT JOIN."
    r = client.post("/api/documents", files={"file": ("join_runbook.md", text, "text/markdown")}, headers=eng)
    assert r.status_code == 201 and r.json()["status"] == "indexed" and r.json()["chunk_count"] >= 1
    s = client.post("/api/knowledge/search", json={"query": "INNER JOIN drops sales rows"}, headers=viewer).json()
    assert s["results"] and s["results"][0]["source"] == "join_runbook.md"
    bad = client.post("/api/documents", files={"file": ("evil.exe", b"MZ", "application/octet-stream")}, headers=eng)
    assert bad.status_code == 400
    assert client.post("/api/documents", files={"file": ("x.md", b"x", "text/markdown")}, headers=viewer).status_code == 403
    assert client.delete(f"/api/documents/{r.json()['id']}", headers=eng).status_code == 204
    assert client.delete(f"/api/documents/{r.json()['id']}", headers=eng).status_code == 404


# ------------------------------------------------------------------ websocket
def test_websocket_requires_token_and_streams(client, tokens):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/events"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/events?token=bad"):
            pass
    client.post("/api/demo/scenarios/normal/run", headers=_hdr(tokens["engineer"]))
    with client.websocket_connect(f"/ws/events?token={tokens['viewer']}") as ws:
        ev = ws.receive_json()  # replayed real workflow event
        assert "agent" in ev and "timestamp" in ev
