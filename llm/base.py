"""Provider-agnostic LLM interface. Agents depend on this, never on a vendor SDK."""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Optional, Type, TypeVar

from pydantic import BaseModel

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Raised when an LLM call fails after retries."""


class LLMNotConfiguredError(LLMError):
    """Raised when no provider/API key is configured. Deterministic agents still work."""


class LLMUsage(BaseModel):
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    retries: int = 0


class LLMProvider(ABC):
    """Contract every provider implements."""

    name: str = "base"

    def __init__(self, model: str, temperature: float = 0.1, timeout: int = 60) -> None:
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.last_usage = LLMUsage()

    @abstractmethod
    def _generate_text(self, prompt: str, system: Optional[str]) -> tuple[str, LLMUsage]: ...

    @abstractmethod
    def _generate_structured(self, prompt: str, system: Optional[str],
                             schema: Type[T]) -> tuple[T, LLMUsage]: ...

    def generate_text(self, prompt: str, system: Optional[str] = None, retries: int = 2) -> str:
        text, usage = self._with_retry(lambda: self._generate_text(prompt, system), retries)
        self.last_usage = usage
        return text

    def generate_structured(self, prompt: str, schema: Type[T],
                            system: Optional[str] = None, retries: int = 2) -> T:
        """Return a validated Pydantic object (structured output)."""
        result, usage = self._with_retry(
            lambda: self._generate_structured(prompt, system, schema), retries)
        self.last_usage = usage
        return result

    def _with_retry(self, fn, retries: int):
        last: Optional[Exception] = None
        for attempt in range(retries + 1):
            start = time.perf_counter()
            try:
                result, usage = fn()
                usage.latency_ms = int((time.perf_counter() - start) * 1000)
                usage.retries = attempt
                return result, usage
            except Exception as exc:  # noqa: BLE001 - vendor SDKs raise many types
                last = exc
                logger.warning("%s call failed (attempt %d/%d): %s",
                               self.name, attempt + 1, retries + 1, exc)
                time.sleep(min(2 ** attempt, 8))
        raise LLMError(f"{self.name} failed after {retries + 1} attempts: {last}") from last


class NullProvider(LLMProvider):
    """Used when no LLM is configured. Fails loudly instead of inventing output."""
    name = "none"

    def __init__(self) -> None:
        super().__init__(model="none")

    def _generate_text(self, prompt, system):
        raise LLMNotConfiguredError("No LLM provider configured. Set LLM_PROVIDER and an API key.")

    def _generate_structured(self, prompt, system, schema):
        raise LLMNotConfiguredError("No LLM provider configured. Set LLM_PROVIDER and an API key.")

    def generate_text(self, prompt, system=None, retries=0):  # no point retrying
        raise LLMNotConfiguredError("No LLM provider configured.")

    def generate_structured(self, prompt, schema, system=None, retries=0):
        raise LLMNotConfiguredError("No LLM provider configured.")
