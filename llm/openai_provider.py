"""OpenAI provider (official SDK, structured outputs via `parse`)."""
from __future__ import annotations

from typing import Optional, Type

from llm.base import LLMProvider, LLMUsage, T


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, api_key: str, model: str, temperature: float = 0.1, timeout: int = 60):
        super().__init__(model, temperature, timeout)
        from openai import OpenAI  # lazy import
        self._client = OpenAI(api_key=api_key, timeout=timeout)

    @staticmethod
    def _messages(prompt: str, system: Optional[str]) -> list[dict]:
        msgs = [{"role": "system", "content": system}] if system else []
        msgs.append({"role": "user", "content": prompt})
        return msgs

    @staticmethod
    def _usage(resp) -> LLMUsage:
        u = getattr(resp, "usage", None)
        return LLMUsage(tokens_in=getattr(u, "prompt_tokens", 0) or 0,
                        tokens_out=getattr(u, "completion_tokens", 0) or 0)

    def _generate_text(self, prompt: str, system: Optional[str]):
        resp = self._client.chat.completions.create(
            model=self.model, messages=self._messages(prompt, system),
            temperature=self.temperature)
        return resp.choices[0].message.content or "", self._usage(resp)

    def _generate_structured(self, prompt: str, system: Optional[str], schema: Type[T]):
        resp = self._client.beta.chat.completions.parse(
            model=self.model, messages=self._messages(prompt, system),
            temperature=self.temperature, response_format=schema)
        parsed = resp.choices[0].message.parsed
        if parsed is None:
            raise ValueError("Model returned no parsable structured output")
        return parsed, self._usage(resp)
