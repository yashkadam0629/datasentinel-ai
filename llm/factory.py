"""Builds the configured LLM provider. Switch providers via LLM_PROVIDER only."""
from __future__ import annotations

import logging

from backend.config import Settings, get_settings
from llm.base import LLMProvider, NullProvider

logger = logging.getLogger(__name__)


def get_llm_provider(settings: Settings | None = None) -> LLMProvider:
    """Return the provider named in settings, or NullProvider if unconfigured."""
    s = settings or get_settings()
    if not s.llm_api_key_configured():
        logger.warning("LLM provider '%s' not configured; LLM features disabled.", s.llm_provider)
        return NullProvider()
    if s.llm_provider == "gemini":
        from llm.gemini_provider import GeminiProvider
        return GeminiProvider(s.gemini_api_key.get_secret_value(), s.gemini_model,
                              s.llm_temperature, s.llm_timeout_seconds)
    from llm.openai_provider import OpenAIProvider
    return OpenAIProvider(s.openai_api_key.get_secret_value(), s.openai_model,
                          s.llm_temperature, s.llm_timeout_seconds)
