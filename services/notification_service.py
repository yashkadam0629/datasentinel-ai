"""Notifications: in-app records plus pluggable delivery channels (email, webhook).

Design
* The in-app record (`Notification`) is always created by IncidentService when something happens.
* `NotificationService.dispatch` then fans it out over external *channels*. A channel is any object with
  `name`, `configured` and `send(message, recipient)`; add Slack, Teams, PagerDuty... by writing one class
  and registering it, nothing else changes.
* Email goes only to users who opted in for that kind (preferences). The webhook is an operator-level
  channel configured in the environment and receives every kind.
* Delivery runs in a background thread so a slow mail server never blocks an API request, and every
  attempt (sent or failed) is recorded in `NotificationDelivery` so failures are visible, not silent.
"""
from __future__ import annotations

import logging
import re
import smtplib
import ssl
from abc import ABC, abstractmethod
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Callable, Iterable, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import Settings
from database.models import Notification, NotificationDelivery, NotificationPreference, User

logger = logging.getLogger("audit.notify")

KINDS: dict[str, str] = {
    "critical_incident": "New critical or high-severity incident",
    "validation_failed": "A proposed fix failed validation",
    "pending_approval": "A fix is waiting for approval",
    "resolved": "An incident was resolved and verified",
}
DEFAULT_PREF = {"in_app": True, "email": False}


class ChannelError(Exception):
    """Delivery failed; the message is safe to store and show (never contains credentials)."""


@dataclass(frozen=True)
class Message:
    kind: str
    title: str
    body: str
    link: Optional[str] = None


def _clean(text: str, limit: int = 300) -> str:
    return re.sub(r"[\r\n\t\x00-\x1f]+", " ", text).strip()[:limit]


class Channel(ABC):
    name: str = "channel"
    per_user: bool = True      # True: one delivery per opted-in user; False: a single operator-level delivery

    @property
    @abstractmethod
    def configured(self) -> bool: ...

    @abstractmethod
    def send(self, message: Message, recipient: Optional[str]) -> None: ...


class EmailChannel(Channel):
    name, per_user = "email", True

    def __init__(self, s: Settings) -> None:
        self.s = s

    @property
    def configured(self) -> bool:
        return self.s.email_configured()

    def send(self, message: Message, recipient: Optional[str]) -> None:
        s = self.s
        msg = EmailMessage()
        msg["Subject"] = _clean(f"[DataSentinel] {message.title}", 200)   # header-injection safe
        msg["From"], msg["To"] = s.smtp_from, recipient
        msg.set_content(f"{message.title}\n\n{message.body}\n" + (f"\nOpen in DataSentinel: {message.link}\n" if message.link else "")
                        + "\nYou receive this because of your notification preferences.\n")
        try:
            if s.smtp_security == "ssl":
                server: smtplib.SMTP = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds,
                                                         context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds)
            with server:
                if s.smtp_security == "starttls":
                    server.starttls(context=ssl.create_default_context())
                if s.smtp_username:
                    server.login(s.smtp_username, s.smtp_password.get_secret_value() if s.smtp_password else "")
                server.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise ChannelError(f"{type(exc).__name__}: {exc}"[:300]) from exc


class WebhookChannel(Channel):
    """Posts JSON ({text, kind, title, body, link}); Slack and Teams incoming webhooks accept the `text` field."""
    name, per_user = "webhook", False

    def __init__(self, s: Settings) -> None:
        self.s = s

    @property
    def configured(self) -> bool:
        return self.s.webhook_configured()

    def send(self, message: Message, recipient: Optional[str]) -> None:
        url = self.s.notify_webhook_url.get_secret_value()  # type: ignore[union-attr]
        payload = {"text": f"*{message.title}*\n{message.body}" + (f"\n{message.link}" if message.link else ""),
                   "kind": message.kind, "title": message.title, "body": message.body, "link": message.link}
        try:
            r = httpx.post(url, json=payload, timeout=self.s.smtp_timeout_seconds)
            r.raise_for_status()
        except httpx.HTTPError as exc:   # the URL may hold a token, so report only the exception type and status
            status = getattr(getattr(exc, "response", None), "status_code", None)
            raise ChannelError(f"{type(exc).__name__}" + (f" (HTTP {status})" if status else "")) from exc


def get_prefs(db: Session, user_id: str) -> dict[str, dict[str, bool]]:
    rows = {p.kind: p for p in db.scalars(select(NotificationPreference).where(NotificationPreference.user_id == user_id))}
    return {k: ({"in_app": rows[k].in_app, "email": rows[k].email} if k in rows else dict(DEFAULT_PREF)) for k in KINDS}


def set_prefs(db: Session, user_id: str, prefs: dict[str, dict[str, bool]]) -> dict[str, dict[str, bool]]:
    unknown = set(prefs) - set(KINDS)
    if unknown:
        raise ValueError(f"Unknown notification kind(s): {sorted(unknown)}")
    existing = {p.kind: p for p in db.scalars(select(NotificationPreference).where(NotificationPreference.user_id == user_id))}
    for kind, v in prefs.items():
        row = existing.get(kind) or NotificationPreference(user_id=user_id, kind=kind)
        row.in_app, row.email = bool(v.get("in_app", True)), bool(v.get("email", False))
        db.add(row)
    db.commit()
    return get_prefs(db, user_id)


class NotificationService:
    def __init__(self, settings: Settings, session_factory: Callable[[], Session], *, channels: Optional[list[Channel]] = None,
                 background: bool = True) -> None:
        self.settings, self.session_factory = settings, session_factory
        self.channels: list[Channel] = channels if channels is not None else [EmailChannel(settings), WebhookChannel(settings)]
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="notify") if background else None
        self._futures: list[Future] = []

    def status(self) -> dict[str, bool]:
        return {"in_app": True, **{c.name: c.configured for c in self.channels}}

    def link_for(self, n: Notification) -> Optional[str]:
        return f"{self.settings.app_base_url.rstrip('/')}/#/incident/{n.incident_id}" if n.incident_id else None

    def dispatch(self, notifications: Iterable[Notification]) -> None:
        """Hand freshly created notifications to the channels (returns immediately when background=True)."""
        items = [(n.id, Message(n.kind, n.title, n.body, self.link_for(n))) for n in notifications]
        if not items or not any(c.configured for c in self.channels):
            return
        if self._pool:
            self._futures.append(self._pool.submit(self._deliver, items))
        else:
            self._deliver(items)

    def flush(self, timeout: float = 15) -> None:
        """Wait for queued deliveries (used by tests and graceful shutdown)."""
        for f in self._futures:
            f.result(timeout=timeout)
        self._futures.clear()

    def _deliver(self, items: list[tuple[str, Message]]) -> None:
        db = self.session_factory()
        try:
            for nid, msg in items:
                for ch in self.channels:
                    if not ch.configured:
                        continue
                    for recipient in self._recipients(db, ch, msg.kind):
                        self._send_one(db, nid, ch, msg, recipient)
            db.commit()
        except Exception:  # noqa: BLE001 - a notification problem must never affect incident handling
            logger.exception("notification dispatch failed")
            db.rollback()
        finally:
            db.close()

    @staticmethod
    def _recipients(db: Session, ch: Channel, kind: str) -> list[Optional[str]]:
        if not ch.per_user:
            return [None]
        if ch.name != "email":
            return []
        opted = db.scalars(select(NotificationPreference.user_id).where(NotificationPreference.kind == kind, NotificationPreference.email.is_(True)))
        return [u.email for u in db.scalars(select(User).where(User.id.in_(list(opted)), User.is_active.is_(True)))] if opted else []

    @staticmethod
    def _send_one(db: Session, nid: str, ch: Channel, msg: Message, recipient: Optional[str]) -> NotificationDelivery:
        try:
            ch.send(msg, recipient)
            row = NotificationDelivery(notification_id=nid, channel=ch.name, recipient=recipient, status="sent")
        except ChannelError as exc:
            logger.warning("delivery via %s to %s failed: %s", ch.name, recipient, exc)
            row = NotificationDelivery(notification_id=nid, channel=ch.name, recipient=recipient, status="failed", error=str(exc))
        db.add(row)
        return row

    def send_test(self, db: Session, recipient_email: str) -> list[dict]:
        """Synchronously send a test message over every configured channel; returns one result per channel."""
        msg = Message("test", "DataSentinel test notification", "If you can read this, the channel works.", self.settings.app_base_url)
        out = []
        for ch in self.channels:
            if not ch.configured:
                out.append({"channel": ch.name, "status": "not_configured"})
                continue
            try:
                ch.send(msg, recipient_email if ch.per_user else None)
                out.append({"channel": ch.name, "status": "sent", "recipient": recipient_email if ch.per_user else None})
            except ChannelError as exc:
                out.append({"channel": ch.name, "status": "failed", "error": str(exc)})
        return out
