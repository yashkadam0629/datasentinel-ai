"""Authentication, authorisation and rate limiting.

* Passwords: bcrypt (72-byte input limit is validated, never silently truncated).
* Tokens: signed JWT (HS256) with an expiry; the user is re-loaded from the DB on every request, so a
  deactivated user or a changed role takes effect immediately.
* Roles: viewer (read only) < engineer (run, approve, upload) < admin (settings, users, demo reset).
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Annotated, Callable, Optional

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from backend.config import Settings, get_settings
from database.database import SessionLocal, get_db
from database.models import User

logger = logging.getLogger("audit.auth")
ALGORITHM = "HS256"
ROLE_RANK = {"viewer": 0, "engineer": 1, "admin": 2}
_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    raw = password.encode()
    if len(raw) > 72:
        raise ValueError("Password must be at most 72 bytes")
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], hashed.encode())
    except ValueError:
        return False


def create_access_token(user: User, settings: Optional[Settings] = None) -> str:
    s = settings or get_settings()
    exp = datetime.now(timezone.utc) + timedelta(minutes=s.access_token_expire_minutes)
    return jwt.encode({"sub": user.id, "role": user.role, "exp": exp}, s.secret_key.get_secret_value(), algorithm=ALGORITHM)


def decode_token(token: str, settings: Optional[Settings] = None) -> Optional[str]:
    """Return the user id from a valid token, or None."""
    s = settings or get_settings()
    try:
        return jwt.decode(token, s.secret_key.get_secret_value(), algorithms=[ALGORITHM]).get("sub")
    except jwt.PyJWTError:
        return None


def user_from_token(db: Session, token: str) -> Optional[User]:
    uid = decode_token(token)
    user = db.get(User, uid) if uid else None
    return user if user and user.is_active else None


def get_current_user(db: Annotated[Session, Depends(get_db)],
                     creds: Annotated[Optional[HTTPAuthorizationCredentials], Depends(_bearer)]) -> User:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    user = user_from_token(db, creds.credentials)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_role(minimum: str) -> Callable[[User], User]:
    """Dependency factory: the caller must have at least `minimum` role."""
    def checker(user: CurrentUser) -> User:
        if ROLE_RANK.get(user.role, -1) < ROLE_RANK[minimum]:
            logger.warning("DENIED user=%s role=%s needs=%s", user.id, user.role, minimum)
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires the '{minimum}' role")
        return user
    return checker


Engineer = Annotated[User, Depends(require_role("engineer"))]
Admin = Annotated[User, Depends(require_role("admin"))]


class RateLimiter:
    """In-process sliding-window limiter keyed by client address. Single-process only; use a shared
    store (e.g. Redis) when running several workers."""

    def __init__(self, calls_getter: Callable[[], int], window_seconds: int = 60, name: str = "default") -> None:
        self.calls_getter, self.window, self.name = calls_getter, window_seconds, name
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def __call__(self, request: Request) -> None:
        key = request.client.host if request.client else "unknown"
        now, limit = time.monotonic(), self.calls_getter()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= limit:
                retry = int(self.window - (now - q[0])) + 1
                raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Rate limit exceeded; try again later",
                                    headers={"Retry-After": str(retry)})
            q.append(now)


auth_limiter = RateLimiter(lambda: get_settings().rate_limit_auth_per_min, name="auth")
run_limiter = RateLimiter(lambda: get_settings().rate_limit_run_per_min, name="run")
