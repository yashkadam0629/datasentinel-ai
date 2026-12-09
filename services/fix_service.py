"""Applies APPROVED fixes to approved files with backup, stale-check and rollback."""
from __future__ import annotations

import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from validation.code_safety import BASE_DIR, DEFAULT_APPROVED_ROOTS, is_approved_path

logger = logging.getLogger("audit.fix")


class FixApplyError(Exception):
    pass


class FixApplier:
    def __init__(self, approved_roots: Optional[Iterable[Path]] = None, backup_dir: Optional[Path] = None) -> None:
        self.roots = list(approved_roots) if approved_roots is not None else DEFAULT_APPROVED_ROOTS
        self.backup_dir = Path(backup_dir) if backup_dir else BASE_DIR / "backups"

    def apply(self, fix: dict[str, Any], approval: Optional[dict[str, Any]]) -> dict[str, Any]:
        """Write the approved code. Refuses without approval, outside approved dirs, or on a stale file."""
        if not approval or approval.get("decision") != "approve":
            raise FixApplyError("No explicit approval recorded; refusing to apply")
        if fix.get("stage") != "approved" or approval.get("fix_version") != fix.get("version"):
            raise FixApplyError("Fix is not in 'approved' state for this version")
        target = Path(fix["target_file"])
        if not is_approved_path(target, self.roots):
            raise FixApplyError(f"{target} is outside approved directories")
        if target.read_text() != fix["original_code"]:
            raise FixApplyError("Target file changed since the fix was generated (stale); regenerate the fix")

        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        backup = self.backup_dir / f"{stamp}_{target.name}"
        shutil.copy2(target, backup)
        target.write_text(fix["proposed_code"])
        logger.info("APPLIED fix v%s to %s by user %s (backup %s)", fix["version"], target,
                    approval.get("user_id"), backup)
        return {"applied_at": datetime.now(timezone.utc).isoformat(), "backup_path": str(backup),
                "target_file": str(target), "fix_version": fix["version"]}

    def rollback(self, backup_path: str, target_file: str) -> None:
        backup, target = Path(backup_path), Path(target_file)
        if not backup.exists() or not is_approved_path(target, self.roots):
            raise FixApplyError("Backup missing or target outside approved directories")
        shutil.copy2(backup, target)
        logger.info("ROLLED BACK %s from %s", target, backup)
