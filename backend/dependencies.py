"""Shared FastAPI dependencies (dependency injection)."""
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from backend.config import Settings, get_settings
from database.database import get_db
from llm.base import LLMProvider
from llm.factory import get_llm_provider

DbSession = Annotated[Session, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings)]


def llm_dependency() -> LLMProvider:
    return get_llm_provider()


LLM = Annotated[LLMProvider, Depends(llm_dependency)]
