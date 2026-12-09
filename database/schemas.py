"""Pydantic request/response schemas for the API (input validation lives here)."""
from __future__ import annotations

import re
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

from services.anomaly_detection import Thresholds
from dataclasses import fields

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
THRESHOLD_KEYS = {f.name for f in fields(Thresholds)}


def _check_email(v: str) -> str:
    v = v.strip().lower()
    if not EMAIL_RE.match(v) or len(v) > 255:
        raise ValueError("Invalid email address")
    return v


class RegisterRequest(BaseModel):
    email: str
    password: str = Field(min_length=8)
    full_name: str = Field(default="", max_length=255)

    _email = field_validator("email")(_check_email)

    @field_validator("password")
    @classmethod
    def _pw(cls, v: str) -> str:
        if len(v.encode()) > 72:
            raise ValueError("Password must be at most 72 bytes")
        return v


class LoginRequest(BaseModel):
    email: str
    password: str

    _email = field_validator("email")(_check_email)


class UserOut(BaseModel):
    id: str
    email: str
    full_name: str
    role: str
    is_active: bool


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class RoleUpdate(BaseModel):
    role: str = Field(pattern="^(viewer|engineer|admin)$")


BOOL_KEYS = {f.name for f in fields(Thresholds) if f.name.startswith("use_")}
INT_KEYS = {"rolling_window", "min_history", "seasonal_min_samples"}


def validate_thresholds(v: dict[str, Any]) -> dict[str, Any]:
    unknown = set(v) - THRESHOLD_KEYS
    if unknown:
        raise ValueError(f"Unknown threshold(s): {sorted(unknown)}. Allowed: {sorted(THRESHOLD_KEYS)}")
    for k, val in v.items():
        if k in BOOL_KEYS:
            if not isinstance(val, bool):
                raise ValueError(f"'{k}' must be true or false")
        elif isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0 or val > 1_000_000:
            raise ValueError(f"Threshold '{k}' must be a positive number")
        elif k in INT_KEYS and int(val) != val:
            raise ValueError(f"Threshold '{k}' must be a whole number")
    return v


class PipelineCreate(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_\-]{1,59}$")
    description: str = Field(default="", max_length=1000)
    source: str = Field(default="", max_length=255)
    destination: str = Field(default="", max_length=255)
    airflow_dag_id: Optional[str] = Field(default=None, max_length=120)
    depends_on: list[str] = Field(default_factory=list, max_length=20)  # pipeline ids
    thresholds: dict[str, Any] = Field(default_factory=dict)

    _t = field_validator("thresholds")(validate_thresholds)


class ThresholdsUpdate(BaseModel):
    thresholds: dict[str, Any]

    _t = field_validator("thresholds")(validate_thresholds)


class RunRequest(BaseModel):
    scenario: str = Field(default="normal", max_length=60)


class DecisionRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=1000)
    fix_version: Optional[int] = Field(default=None, ge=1)  # optional stale-check from the UI


class EditRequest(DecisionRequest):
    code: str = Field(min_length=1, max_length=100_000)


class ChannelPref(BaseModel):
    in_app: bool = True
    email: bool = False


class PreferencesUpdate(BaseModel):
    preferences: dict[str, ChannelPref]


class DocumentOut(BaseModel):
    id: str
    filename: str
    doc_type: str
    category: str
    status: str
    chunk_count: int
    error: Optional[str] = None


class RetrievalTestRequest(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    k: int = Field(default=5, ge=1, le=20)
    category: Optional[str] = Field(default=None, max_length=40)
