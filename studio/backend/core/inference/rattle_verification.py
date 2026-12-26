# SPDX-License-Identifier: MIT
"""Proof-based Rattle & AnTT acceptance gate for Unsloth Studio."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

_BYPASS_RE = re.compile(r"(--unproved|proved\s*=\s*False|\baxiom\b)", re.I)


def compute_project_revision(project_dir: str | Path) -> str:
    root = Path(project_dir)
    if not root.is_dir():
        return ""
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in {".rt", ".antt", ".bzl", ".toml"} or path.name == "BUILD":
            try:
                h.update(str(path.relative_to(root)).encode("utf-8"))
                h.update(path.read_bytes())
            except OSError:
                continue
    return h.hexdigest()


class RattleAcceptanceTracker:
    """Blocks false completion claims on Rattle formal verification tasks."""

    def __init__(self, project_dir: str | Path | None = None) -> None:
        self.project_dir = Path(project_dir) if project_dir else None
        self.required = False
        self.last_verified_revision: str | None = None
        self.last_command = ""
        self.last_exit_code: int | None = None
        self.rejected_reason: str | None = None

    def mark_required(self) -> None:
        self.required = True

    def record_verification(self, *, command: str, exit_code: int, output: str = "") -> dict[str, Any]:
        self.last_command = command
        self.last_exit_code = exit_code
        if _BYPASS_RE.search(command) or _BYPASS_RE.search(output):
            self.last_verified_revision = None
            self.rejected_reason = "Proof bypass (--unproved, proved=False, or unauthorized axiom) detected."
            return {"accepted": False, "reason": self.rejected_reason}
        if "antt" in command.lower() and "rattle" not in command.lower():
            self.last_verified_revision = None
            self.rejected_reason = "Standalone AnTT check cannot substitute for a full Rattle program build."
            return {"accepted": False, "reason": self.rejected_reason}
        if exit_code != 0:
            self.last_verified_revision = None
            self.rejected_reason = f"Verification command exited with code {exit_code}."
            return {"accepted": False, "reason": self.rejected_reason}
        self.rejected_reason = None
        self.last_verified_revision = compute_project_revision(self.project_dir) if self.project_dir else "ok"
        return {"accepted": True, "revision": self.last_verified_revision}

    def can_complete(self) -> dict[str, Any]:
        if not self.required:
            return {"ok": True}
        if not self.last_verified_revision:
            return {"ok": False, "reason": self.rejected_reason or "RATTLE_VERIFICATION_REQUIRED"}
        if self.project_dir:
            current = compute_project_revision(self.project_dir)
            if current != self.last_verified_revision:
                return {"ok": False, "reason": "Source/spec/proof files changed after verification; re-run full Rattle build."}
        return {"ok": True, "revision": self.last_verified_revision}
