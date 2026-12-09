"""Google Gemini provider (google-genai SDK)."""
from __future__ import annotations

from typing import Optional, Type

from llm.base import LLMProvider, LLMUsage, T


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, api_key: str, model: str, temperature: float = 0.1, timeout: int = 60):
        super().__init__(model, temperature, timeout)
        from google import genai  # lazy import: only needed if this provider is used
        self._genai = genai
        self._client = genai.Client(api_key=api_key)

    def _config(self, system: Optional[str], **extra):
        from google.genai import types
        return types.GenerateContentConfig(
            system_instruction=system, temperature=self.temperature, **extra)

    @staticmethod
    def _usage(resp) -> LLMUsage:
        meta = getattr(resp, "usage_metadata", None)
        return LLMUsage(
            tokens_in=getattr(meta, "prompt_token_count", 0) or 0,
            tokens_out=getattr(meta, "candidates_token_count", 0) or 0,
        )

    def _generate_text(self, prompt: str, system: Optional[str]):
        resp = self._client.models.generate_content(
            model=self.model, contents=prompt, config=self._config(system))
        return resp.text or "", self._usage(resp)

    def _generate_structured(self, prompt: str, system: Optional[str], schema: Type[T]):
        resp = self._client.models.generate_content(
            model=self.model, contents=prompt,
            config=self._config(system, response_mime_type="application/json",
                                response_schema=schema))
        parsed = resp.parsed if isinstance(resp.parsed, schema) else schema.model_validate_json(resp.text)
        return parsed, self._usage(resp)
