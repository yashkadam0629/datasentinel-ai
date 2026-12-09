"""Base class giving every agent logging, timing, metrics, error handling and events."""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Type, TypeVar

from pydantic import BaseModel

from agents.shared_state import WorkflowState
from llm.base import LLMError, LLMProvider, NullProvider

T = TypeVar("T", bound=BaseModel)
EventSink = Callable[[dict[str, Any]], None]


class BaseAgent(ABC):
    """Subclasses implement `_run(state) -> partial state update`.

    `run` wraps it: it times the call, records tool/LLM usage, emits structured events
    (to the state audit trail and an optional live sink) and converts exceptions into
    error entries rather than crashing the workflow.
    """

    name: str = "base"
    display_name: str = "Base Agent"
    system_prompt: str = ""

    def __init__(self, llm: Optional[LLMProvider] = None, event_sink: Optional[EventSink] = None):
        self.llm = llm
        self.event_sink = event_sink
        self.logger = logging.getLogger(f"agents.{self.name}")
        self._reset_metrics()

    # ---- LLM helpers -------------------------------------------------------------
    @property
    def llm_available(self) -> bool:
        return self.llm is not None and not isinstance(self.llm, NullProvider)

    def llm_structured(self, prompt: str, schema: Type[T], system: Optional[str] = None) -> Optional[T]:
        """Structured LLM call. Returns None (never raises) when the LLM is missing/failing,
        so deterministic logic keeps working."""
        if not self.llm_available:
            return None
        self.track_tool("llm_structured")
        try:
            obj = self.llm.generate_structured(prompt, schema, system=system or self.system_prompt)  # type: ignore[union-attr]
        except LLMError as exc:
            self.logger.warning("LLM call failed: %s", exc)
            self.llm_error = str(exc)
            self._api_errors += 1
            return None
        usage = self.llm.last_usage  # type: ignore[union-attr]
        self._tokens_in += usage.tokens_in
        self._tokens_out += usage.tokens_out
        self._retries += usage.retries
        self.llm_used = True
        return obj

    def track_tool(self, tool: str) -> None:
        self._tool_calls += 1
        self.logger.debug("tool call: %s", tool)

    # ---- execution wrapper ---------------------------------------------------------
    def run(self, state: WorkflowState) -> dict[str, Any]:
        self._reset_metrics()
        start = time.perf_counter()
        events = [self._event(state, "started", f"{self.display_name} started")]
        try:
            update = self._run(state)
        except Exception as exc:  # noqa: BLE001 - agents must not crash the graph
            self.logger.exception("%s failed", self.name)
            err = self._event(state, "error", f"{self.display_name} failed: {exc}",
                              duration_ms=int((time.perf_counter() - start) * 1000), error=str(exc))
            events.append(err)
            return {"errors": [f"{self.name}: {exc}"], "events": events,
                    "status": f"error:{self.name}"}
        message = update.pop("_message", f"{self.display_name} completed")
        data = update.pop("_data", {})
        events.append(self._event(state, "success", message,
                                  duration_ms=int((time.perf_counter() - start) * 1000), data=data))
        update["events"] = events
        return update

    @abstractmethod
    def _run(self, state: WorkflowState) -> dict[str, Any]:
        """Return a partial state update. May include `_message` and `_data` for the event."""

    # ---- internals ---------------------------------------------------------------------
    def _reset_metrics(self) -> None:
        self._tool_calls = self._tokens_in = self._tokens_out = self._retries = self._api_errors = 0
        self.llm_used = False
        self.llm_error: Optional[str] = None

    def _event(self, state: WorkflowState, status: str, message: str, **extra: Any) -> dict[str, Any]:
        event = {
            "agent": self.name, "display_name": self.display_name, "status": status,
            "message": message, "workflow_id": state.get("workflow_id"),
            "incident_id": state.get("incident_id"),
            "tool_calls": self._tool_calls, "api_errors": self._api_errors, "tokens_in": self._tokens_in,
            "tokens_out": self._tokens_out, "retries": self._retries,
            "llm_used": self.llm_used, "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": extra.pop("duration_ms", None), "data": extra.pop("data", {}),
            **extra,
        }
        self.logger.info("[%s] %s: %s", self.name, status, message)
        if self.event_sink:
            try:
                self.event_sink(event)
            except Exception:  # noqa: BLE001
                self.logger.exception("event sink failed")
        return event
