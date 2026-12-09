"""Feature G: preferences, email + webhook channels, delivery log. Uses a real local SMTP and HTTP server."""
import json
import socketserver
import threading
from email import message_from_string
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.config import Settings
from backend.main import app
from database.database import SessionLocal
from database.models import Notification, NotificationDelivery, User
from services.notification_service import KINDS, NotificationService, get_prefs, set_prefs


# ------------------------------------------------------------------ tiny real servers
class _SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        w = lambda s: self.wfile.write((s + "\r\n").encode())  # noqa: E731
        w("220 test ESMTP")
        data_mode, buf, rcpt = False, [], []
        for raw in self.rfile:
            line = raw.decode().rstrip("\r\n")
            if data_mode:
                if line == ".":
                    self.server.inbox.append({"rcpt": list(rcpt), "raw": "\n".join(buf)})
                    data_mode, buf = False, []
                    w("250 queued")
                else:
                    buf.append(line)
                continue
            cmd = line.upper()
            if cmd.startswith("EHLO") or cmd.startswith("HELO"):
                w("250 test")
            elif cmd.startswith("MAIL"):
                rcpt.clear(); w("250 ok")
            elif cmd.startswith("RCPT"):
                rcpt.append(line.split(":", 1)[1].strip(" <>")); w("250 ok")
            elif cmd == "DATA":
                data_mode = True; w("354 go")
            elif cmd == "QUIT":
                w("221 bye"); return
            else:
                w("250 ok")


class FakeSMTP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _SMTPHandler)
        self.inbox = []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.server_address[1]


@pytest.fixture()
def smtp():
    s = FakeSMTP()
    yield s
    s.shutdown(); s.server_close()


@pytest.fixture()
def hook():
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200); self.end_headers()

        def log_message(self, *a): ...
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, got
    srv.shutdown(); srv.server_close()


def _settings(smtp_port=None, webhook=None, **kw):
    return Settings(email_enabled=smtp_port is not None, smtp_host="127.0.0.1", smtp_port=smtp_port or 25, smtp_security="none",
                    notify_webhook_url=webhook, app_base_url="http://ds.test", smtp_timeout_seconds=2, **kw)


@pytest.fixture()
def users():
    from backend.security import hash_password
    import uuid
    tag = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        a = User(email=f"opt-in-{tag}@x.io", hashed_password=hash_password("password123"), role="engineer")
        b = User(email=f"opt-out-{tag}@x.io", hashed_password=hash_password("password123"), role="viewer")
        c = User(email=f"inactive-{tag}@x.io", hashed_password=hash_password("password123"), role="viewer", is_active=False)
        db.add_all([a, b, c]); db.commit()
        for u in (a, c):
            set_prefs(db, u.id, {"pending_approval": {"in_app": True, "email": True}})
        yield a, b, c


def _note(kind="pending_approval", title="Fix v1 awaits approval (demo)", incident_id="inc-1"):
    with SessionLocal() as db:
        n = Notification(kind=kind, title=title, body="Review the diff.", incident_id=incident_id)
        db.add(n); db.commit(); db.refresh(n)
        return n


# ------------------------------------------------------------------ unit
def test_email_goes_only_to_opted_in_active_users(smtp, users):
    a, b, c = users
    svc = NotificationService(_settings(smtp.port), SessionLocal, background=False)
    svc.dispatch([_note()])
    assert [m["rcpt"] for m in smtp.inbox if a.email in m["rcpt"] or b.email in m["rcpt"] or c.email in m["rcpt"]] == [[a.email]]
    msg = message_from_string(next(m["raw"] for m in smtp.inbox if a.email in m["rcpt"]))
    assert msg["Subject"].startswith("[DataSentinel] Fix v1 awaits approval")
    assert "http://ds.test/#/incident/inc-1" in msg.get_payload(decode=True).decode()
    with SessionLocal() as db:
        d = db.scalars(select(NotificationDelivery).where(NotificationDelivery.recipient == a.email)).one()
        assert d.status == "sent" and d.channel == "email"


def test_other_kinds_are_not_emailed(smtp, users):
    a, *_ = users
    NotificationService(_settings(smtp.port), SessionLocal, background=False).dispatch([_note(kind="resolved", title="Resolved: x")])
    assert not any(a.email in m["rcpt"] for m in smtp.inbox)


def test_subject_header_injection_is_neutralised(smtp, users):
    a, *_ = users
    NotificationService(_settings(smtp.port), SessionLocal, background=False).dispatch(
        [_note(title="Evil\r\nBcc: attacker@evil.io\r\nSubject: pwned")])
    raw = next(m["raw"] for m in smtp.inbox if a.email in m["rcpt"])
    head = raw.split("\n\n", 1)[0]
    assert "attacker@evil.io" not in " ".join(l for l in head.splitlines() if l.lower().startswith("bcc"))
    assert not any(l.lower().startswith("bcc:") for l in head.splitlines())


def test_failed_delivery_is_recorded_not_raised(users):
    a, *_ = users
    svc = NotificationService(_settings(1), SessionLocal, background=False)   # nothing listens on port 1
    svc.dispatch([_note(title="will fail")])
    with SessionLocal() as db:
        d = db.scalars(select(NotificationDelivery).where(NotificationDelivery.recipient == a.email).order_by(NotificationDelivery.created_at.desc())).first()
        assert d.status == "failed" and d.error


def test_webhook_channel_receives_every_kind(hook):
    srv, got = hook
    svc = NotificationService(_settings(webhook=f"http://127.0.0.1:{srv.server_port}/secret-token"), SessionLocal, background=False)
    svc.dispatch([_note(kind="resolved", title="Resolved: demo")])
    assert got and got[0]["kind"] == "resolved" and "Resolved: demo" in got[0]["text"]
    assert svc.status() == {"in_app": True, "email": False, "webhook": True}


def test_webhook_failure_does_not_leak_the_url():
    svc = NotificationService(_settings(webhook="http://127.0.0.1:1/very-secret-token"), SessionLocal, background=False)
    res = svc.send_test(SessionLocal(), "a@b.io")
    hook_res = next(r for r in res if r["channel"] == "webhook")
    assert hook_res["status"] == "failed" and "very-secret-token" not in json.dumps(hook_res)


def test_no_channels_configured_is_a_noop():
    svc = NotificationService(_settings(), SessionLocal, background=False)
    svc.dispatch([_note()])   # must not raise
    assert svc.status()["email"] is False


def test_preferences_defaults_and_validation(users):
    _, b, _ = users
    with SessionLocal() as db:
        assert get_prefs(db, b.id) == {k: {"in_app": True, "email": False} for k in KINDS}
        with pytest.raises(ValueError):
            set_prefs(db, b.id, {"bogus": {"in_app": True, "email": True}})


# ------------------------------------------------------------------ API + end to end
@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _login(client, email, role):
    r = client.post("/api/auth/register", json={"email": email, "password": "password123"})
    if r.status_code == 409:
        r = client.post("/api/auth/login", json={"email": email, "password": "password123"})
    tok = r.json()["access_token"]
    if role != "viewer":
        with SessionLocal() as db:
            u = db.scalars(select(User).where(User.email == email)).one(); u.role = role; db.commit()
    return {"Authorization": f"Bearer {tok}"}


def test_preferences_api_and_in_app_filtering(client):
    h = _login(client, "prefs@x.io", "engineer")
    got = client.get("/api/notifications/preferences", headers=h).json()
    assert set(got["kinds"]) == set(KINDS) and got["channels"]["in_app"] is True
    assert client.put("/api/notifications/preferences", json={"preferences": {"nope": {"in_app": True, "email": False}}}, headers=h).status_code == 422
    n = _note(kind="resolved", title="Resolved: hide-me-test")
    assert any(x["id"] == n.id for x in client.get("/api/notifications", headers=h).json())
    client.put("/api/notifications/preferences", json={"preferences": {"resolved": {"in_app": False, "email": False}}}, headers=h)
    assert not any(x["id"] == n.id for x in client.get("/api/notifications", headers=h).json())
    client.put("/api/notifications/preferences", json={"preferences": {"resolved": {"in_app": True, "email": False}}}, headers=h)


def test_admin_only_endpoints(client):
    v = _login(client, "plain-viewer@x.io", "viewer")
    assert client.get("/api/notifications/deliveries", headers=v).status_code == 403
    assert client.post("/api/notifications/test", headers=v).status_code == 403


def test_pending_approval_email_end_to_end(client, smtp):
    """Run a real scenario; the engineer who opted in gets an email with a link to the incident."""
    h = _login(client, "eng-mail@x.io", "engineer")
    client.put("/api/notifications/preferences", json={"preferences": {"pending_approval": {"in_app": True, "email": True}}}, headers=h)
    container = app.state.container
    original = container.notifier
    container.notifier = NotificationService(_settings(smtp.port), SessionLocal, background=False)
    try:
        iid = client.post("/api/demo/scenarios/record_drop_40/run", headers=h).json()["incident_id"]
        mails = [m for m in smtp.inbox if "eng-mail@x.io" in m["rcpt"]]
        assert mails, "opted-in engineer must receive the pending-approval email"
        assert f"/#/incident/{iid}" in message_from_string(mails[0]["raw"]).get_payload(decode=True).decode()
        admin = _login(client, "mail-admin@x.io", "admin")
        deliveries = client.get("/api/notifications/deliveries", headers=admin).json()
        assert any(d["recipient"] == "eng-mail@x.io" and d["status"] == "sent" for d in deliveries)
        test = client.post("/api/notifications/test", headers=admin).json()
        assert {"channel": "email", "status": "sent", "recipient": "mail-admin@x.io"} in test
    finally:
        container.notifier = original
        client.post("/api/demo/reset", headers=_login(client, "mail-admin@x.io", "admin"))
