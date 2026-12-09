"""In-process event bus feeding the live Agent Activity page over WebSockets.

Every event is a real workflow event emitted by backend code; nothing is simulated.
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class EventBus:
    def __init__(self, history: int = 200) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None  # set at app startup
        self._clients: set[WebSocket] = set()
        self._history: Deque[dict[str, Any]] = deque(maxlen=history)

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        for event in self._history:  # replay recent events to new clients
            await ws.send_json(event)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def publish(self, agent: str, message: str, *, status: str = "info",
                      incident_id: str | None = None, workflow_id: str | None = None,
                      data: dict[str, Any] | None = None) -> dict[str, Any]:
        event = {
            "agent": agent, "message": message, "status": status,
            "incident_id": incident_id, "workflow_id": workflow_id,
            "data": data or {}, "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self._history.append(event)
        dead = []
        for ws in list(self._clients):
            try:
                await ws.send_json(event)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)
        return event

    async def _broadcast(self, event: dict[str, Any]) -> None:
        for ws in list(self._clients):
            try:
                await ws.send_json(event)
            except Exception:  # noqa: BLE001
                self.disconnect(ws)

    def emit(self, event: dict[str, Any]) -> None:
        """Record a workflow event and push it to live clients. Safe to call from any thread."""
        self._history.append(event)
        if self.loop is not None and self.loop.is_running() and self._clients:
            asyncio.run_coroutine_threadsafe(self._broadcast(event), self.loop)

    def publish_threadsafe(self, loop: asyncio.AbstractEventLoop, *args, **kwargs) -> None:
        """For agent code running in worker threads."""
        asyncio.run_coroutine_threadsafe(self.publish(*args, **kwargs), loop)


event_bus = EventBus()
