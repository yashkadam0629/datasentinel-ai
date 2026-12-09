"""End-to-end HTTP smoke test against a RUNNING DataSentinel AI (local or Docker).

    python scripts/api_smoke_test.py                       # http://localhost:8000
    DS_URL=http://localhost:8000 python scripts/api_smoke_test.py

It registers a throw-away account (the first account on a fresh database becomes admin; on a database that
already has users the account is a viewer and the script stops with a clear message), then drives every demo
scenario through the real HTTP API: detection, root cause, approval, rejection, rollback.
Exit code 0 = everything behaved as the scenario catalogue says it should.
"""
from __future__ import annotations

import os
import sys
import time
import uuid

import httpx

BASE = os.environ.get("DS_URL", "http://localhost:8000").rstrip("/") + "/api"
failures: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("  PASS  " if ok else "  FAIL  ") + label)
    if not ok:
        failures.append(label)


def main() -> int:
    c = httpx.Client(base_url=BASE, timeout=180)
    for _ in range(60):                                   # wait for the container to come up
        try:
            if c.get("/health").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    else:
        print("App did not become healthy"); return 2

    email = f"smoke-{uuid.uuid4().hex[:8]}@example.com"
    reg = c.post("/auth/register", json={"email": email, "password": "smoke-test-pass", "full_name": "Smoke"}).json()
    c.headers["Authorization"] = "Bearer " + reg["access_token"]
    if reg["user"]["role"] != "admin":
        print("Account is not admin (database already has users). Use a fresh database/volume."); return 2

    def pending_fix(incident_id: str) -> dict:
        return next(f for f in c.get("/fixes/pending").json() if f["incident_id"] == incident_id)

    def status_of(incident_id: str) -> str:
        return c.get(f"/incidents/{incident_id}").json()["incident"]["status"]

    # NOTE: every scenario injects its fault into the same demo workspace files, so a pending fix must be
    # decided before the next scenario runs; otherwise the stale-file guard (correctly) refuses to apply it.
    print("Scenarios (expected outcome / detection / root cause from the catalogue):")
    catalogue = {s["key"]: s for s in c.get("/demo/scenarios").json()}
    for key, sc in catalogue.items():
        r = c.post(f"/demo/scenarios/{key}/run")
        check(r.status_code == 200, f"{key}: run returns 200")
        body = r.json()
        check(body["outcome"] == sc["expected_outcome"], f"{key}: outcome {body['outcome']} == {sc['expected_outcome']}")
        iid = body.get("incident_id")
        if iid:
            inc = c.get(f"/incidents/{iid}").json()
            check(inc["incident"]["problem_type"] == sc["expected_detection"], f"{key}: detected as {inc['incident']['problem_type']}")
            check(sc["expected_root_cause"] in str(inc), f"{key}: root-cause category {sc['expected_root_cause']} present")

        if key == "record_drop_40":
            print("  -- approval + verification")
            fix = pending_fix(iid)
            check(fix["can_approve"] and fix["validation"]["passed"], "fix validated and approvable")
            check(c.post(f"/fixes/{fix['id']}/approve", json={"reason": "smoke test"}).status_code == 200, "approve returns 200")
            check(status_of(iid) == "resolved", f"incident resolved only after verification (status={status_of(iid)})")
            print("  -- rollback")
            r = c.post(f"/incidents/{iid}/rollback", json={"reason": "smoke test"})
            check(r.status_code == 200, f"rollback returns 200 ({r.status_code})")
        if key == "sql_error":
            print("  -- rejection")
            fix = pending_fix(iid)
            check(c.post(f"/fixes/{fix['id']}/reject", json={"reason": "smoke test"}).status_code == 200, "reject returns 200")
            check(status_of(iid) != "resolved", f"rejected incident not marked resolved (status={status_of(iid)})")

    print("Auth:")
    check(httpx.get(BASE + "/incidents").status_code == 401, "unauthenticated request is refused")

    print(f"\n{'ALL CHECKS PASSED' if not failures else str(len(failures)) + ' CHECK(S) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
