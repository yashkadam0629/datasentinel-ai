"""Sandboxed SQL execution on in-memory SQLite. SELECT-only, authorizer-enforced, time-limited.

Nothing here can touch files or a production database: tables are loaded from DataFrames into
a throwaway in-memory database, and an authorizer denies everything except reads.
"""
from __future__ import annotations

import re
import sqlite3
import time
from typing import Optional

import pandas as pd

from validation.code_safety import strip_sql_noise

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                    getattr(sqlite3, "SQLITE_RECURSIVE", 33)}
_JOIN_RE = re.compile(r"\b((?:INNER|LEFT|RIGHT|FULL|CROSS|NATURAL)(?:\s+OUTER)?\s+)?JOIN\s+(\w+)", re.I)


class SQLExecutionError(Exception):
    pass


class SQLTimeout(SQLExecutionError):
    pass


def _authorizer(action, *_args):
    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


def validate_select_only(sql: str) -> None:
    """Allow exactly one SELECT/WITH statement."""
    cleaned = strip_sql_noise(sql).strip().rstrip(";").strip()
    if not re.match(r"(?i)^(select|with)\b", cleaned):
        raise SQLExecutionError("Only a single SELECT (or WITH ... SELECT) statement is allowed")
    if ";" in cleaned:
        raise SQLExecutionError("Multiple statements are not allowed")


def find_inner_joins(sql: str) -> list[dict]:
    """Locate INNER (or bare) JOINs: [{start, end, table, line}]."""
    found = []
    for m in _JOIN_RE.finditer(sql):
        qualifier = (m.group(1) or "").strip().upper()
        if qualifier in ("", "INNER"):
            found.append({"start": m.start(), "end": m.end(), "table": m.group(2),
                          "line": sql.count("\n", 0, m.start()) + 1})
    return found


class SQLSandbox:
    def __init__(self, timeout_seconds: float = 30.0) -> None:
        self.timeout = timeout_seconds

    def _conn(self, tables: dict[str, pd.DataFrame]) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        for name, df in tables.items():
            if not _IDENT.match(name):
                raise SQLExecutionError(f"Invalid table name: {name!r}")
            df.to_sql(name, conn, index=False)
        conn.set_authorizer(_authorizer)  # set AFTER loading data
        deadline = time.monotonic() + self.timeout
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 50_000)
        return conn

    def run(self, sql: str, tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
        validate_select_only(sql)
        conn = self._conn(tables)
        try:
            return pd.read_sql_query(sql, conn)
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc).lower():
                raise SQLTimeout(f"SQL exceeded {self.timeout}s limit") from exc
            raise SQLExecutionError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            # pandas wraps the driver error and echoes the whole query; report the driver's message only
            cause = exc.__cause__ if isinstance(exc.__cause__, sqlite3.Error) else exc
            first_line = str(cause).splitlines()[0]
            if "interrupted" in first_line.lower():  # our progress handler aborted a runaway query
                raise SQLTimeout(f"SQL exceeded {self.timeout}s limit") from exc
            raise SQLExecutionError(first_line) from exc
        finally:
            conn.close()

    def check_syntax(self, sql: str, table_columns: dict[str, list[str]]) -> tuple[bool, str]:
        """Plan the query against empty tables with the right columns (EXPLAIN, no data)."""
        try:
            validate_select_only(sql)
            empties = {n: pd.DataFrame({c: pd.Series(dtype="object") for c in cols})
                       for n, cols in table_columns.items()}
            conn = self._conn(empties)
            try:
                conn.execute("EXPLAIN " + sql.strip().rstrip(";")).fetchall()
            finally:
                conn.close()
            return True, "SQL parses and plans successfully"
        except Exception as exc:  # noqa: BLE001
            return False, f"SQL check failed: {exc}"
