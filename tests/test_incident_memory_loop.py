"""Feature A end to end: a verified incident teaches the system; a rolled-back one stops teaching."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.main import app
from database.database import SessionLocal
from database.models import User


@pytest.fixture(scope="module")
def eng():
    with TestClient(app) as c:
        r = c.post("/api/auth/register", json={"email": "memory@x.io", "password": "password123"})
        if r.status_code == 409:
            r = c.post("/api/auth/login", json={"email": "memory@x.io", "password": "password123"})
        with SessionLocal() as db:
            u = db.scalars(select(User).where(User.email == "memory@x.io")).one(); u.role = "admin"; db.commit()
        c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        yield c
        c.post("/api/demo/reset")


def _run_and_approve(c):
    iid = c.post("/api/demo/scenarios/record_drop_40/run").json()["incident_id"]
    d = c.get(f"/api/incidents/{iid}").json()
    c.post(f"/api/fixes/{d['fixes'][0]['id']}/approve", json={"reason": "memory test"})
    return iid


def test_verified_fix_is_remembered_and_improves_next_diagnosis(eng):
    c = app.state.container
    first = _run_and_approve(eng)
    assert eng.get(f"/api/incidents/{first}").json()["incident"]["status"] == "resolved"
    assert any(h["incident_id"] == first for h in c.kb.memory.find_similar("INNER JOIN drops sales rows customers"))

    eng.post("/api/demo/reset")            # restore the broken SQL; memory of `first` was forgotten by the reset
    first_again = _run_and_approve(eng)    # remembered again (verified)
    second = eng.post("/api/demo/scenarios/record_drop_40/run").json()["incident_id"]
    d = eng.get(f"/api/incidents/{second}").json()
    sim = (d["rag_evidence"] or {}).get("similar_incidents") or []
    assert sim and sim[0]["outcome"] == "verified" and sim[0]["incident_id"] == first_again
    comps = d["fixes"][0]["validation"]["confidence_breakdown"]["components"]
    assert comps["historical_incidents"] > 0, "a similar verified incident must raise fix confidence"


def test_rolled_back_fix_is_no_longer_offered_as_proven(eng):
    c = app.state.container
    eng.post("/api/demo/reset")
    iid = _run_and_approve(eng)
    assert any(h["incident_id"] == iid for h in c.kb.memory.find_similar("INNER JOIN drops sales rows customers"))
    assert eng.post(f"/api/incidents/{iid}/rollback").status_code == 200
    assert not any(h["incident_id"] == iid for h in c.kb.memory.find_similar("INNER JOIN drops sales rows customers"))
    assert any(h["incident_id"] == iid and h["outcome"] == "rolled_back"
               for h in c.kb.memory.find_similar("INNER JOIN drops sales rows customers", verified_only=False))


def test_escalated_incident_is_not_remembered_as_verified(eng):
    c = app.state.container
    eng.post("/api/demo/reset")
    iid = eng.post("/api/demo/scenarios/duplicate_transactions/run").json()["incident_id"]
    assert not any(h["incident_id"] == iid for h in c.kb.memory.find_similar("duplicate transaction ids")), "unverified must not be returned"


def test_reset_forgets_demo_incidents(eng):
    c = app.state.container
    iid = _run_and_approve(eng)
    assert any(h["incident_id"] == iid for h in c.kb.memory.find_similar("INNER JOIN drops sales rows customers"))
    eng.post("/api/demo/reset")
    assert not any(h["incident_id"] == iid for h in c.kb.memory.find_similar("INNER JOIN drops sales rows customers", verified_only=False))
