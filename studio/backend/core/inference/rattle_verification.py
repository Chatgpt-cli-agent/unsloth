# SPDX-License-Identifier: MIT
"""Proof-based Rattle & AnTT acceptance gate for Unsloth Studio.

Integrated directly into Unsloth's backend tool-execution loop (`tools.py`)
and prompt/skill activation (`routes/inference.py`) so users never need to
explicitly name Rattle or AnTT.
"""

from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path
from typing import Any

RATTLE_COMPILER_PATH = "/home/thegrimreaper/Motherboard_Motel/rattle/rattle/build/rattle"
RATTLE_REPO_PATH = "/home/thegrimreaper/Motherboard_Motel/rattle"

_BYPASS_RE = re.compile(r"(--unproved|proved\s*=\s*False|\baxiom\b)", re.I)
_RATTLE_EXT_RE = re.compile(r"(?:^|[\s'\"`/\\])[\w.-]+\.(?:rt|antt)(?=$|[\s'\"`),:;])", re.I)
_RATTLE_CMD_RE = re.compile(r"\b(rattle|antt)\b", re.I)
_FORMAL_TASK_RE = re.compile(
    r"\b("
    r"formal(?:ly)?\s+verif\w*|"
    r"mathematical(?:ly)?\s+prov\w*|"
    r"proof[- ]based|"
    r"proof\s+obligation\w*|"
    r"proof\s+check\w*|"
    r"counterexample\w*|"
    r"loop\s+invariant\w*|"
    r"verify\s+(?:the\s+)?(?:contract|invariant|theorem|lemma|spec\w*)|"
    r"prove\s+(?:that|the|this|a)\s+\w+"
    r")\b",
    re.I,
)
_EXIT_CODE_RE = re.compile(r"(?:exit\s*(?:code|status)[:=\s]+|returned\s+)(-?\d+)", re.I)

_LOCK = threading.Lock()
_SESSION_TRACKERS: dict[str, "RattleAcceptanceTracker"] = {}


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


def is_rattle_task(text: str) -> bool:
    """Return True when text references Rattle/AnTT or asks for formal verification."""
    s = text or ""
    if not s:
        return False
    return bool(_RATTLE_CMD_RE.search(s) or _RATTLE_EXT_RE.search(s) or _FORMAL_TASK_RE.search(s))


def parse_exit_code(output: str) -> int:
    """Best-effort exit code extraction from Unsloth's formatted terminal output."""
    text = output or ""
    matches = _EXIT_CODE_RE.findall(text)
    if matches:
        try:
            return int(matches[-1])
        except ValueError:
            pass
    if text.lstrip().startswith("Error:") or "[timed out]" in text.lower():
        return 1
    return 0


class RattleAcceptanceTracker:
    """Blocks false completion claims on Rattle formal verification tasks."""

    def __init__(self, project_dir: str | Path | None = None) -> None:
        self.project_dir = Path(project_dir) if project_dir else None
        self.required = False
        self.last_verified_revision: str | None = None
        self.last_command = ""
        self.last_exit_code: int | None = None
        self.rejected_reason: str | None = None

    def mark_required(self, project_dir: str | Path | None = None) -> None:
        self.required = True
        if project_dir:
            p = Path(project_dir)
            if p.is_file():
                p = p.parent
            if p.is_dir():
                self.project_dir = p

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
                return {
                    "ok": False,
                    "reason": "Source/spec/proof files changed after verification; re-run full Rattle build.",
                }
        return {"ok": True, "revision": self.last_verified_revision}


def get_session_rattle_tracker(session_id: str | None) -> RattleAcceptanceTracker:
    key = str(session_id or "default")
    with _LOCK:
        tracker = _SESSION_TRACKERS.get(key)
        if tracker is None:
            tracker = RattleAcceptanceTracker()
            _SESSION_TRACKERS[key] = tracker
        return tracker


def reset_session_rattle_tracker(session_id: str | None) -> None:
    key = str(session_id or "default")
    with _LOCK:
        _SESSION_TRACKERS.pop(key, None)


def observe_file_edit(session_id: str | None, file_path: str | Path | None) -> str:
    """Auto-enable Rattle acceptance gate whenever a .rt or .antt file is edited."""
    if not file_path:
        return ""
    p = Path(file_path)
    if p.suffix.lower() not in {".rt", ".antt"}:
        return ""
    tracker = get_session_rattle_tracker(session_id)
    tracker.mark_required(project_dir=p.parent if p.parent.is_dir() else None)
    tracker.last_verified_revision = None
    tracker.rejected_reason = "Source/spec/proof file edited; full verified Rattle build required."
    return (
        "\n[RATTLE_GATE_REQUIRED] Edited formal verification file "
        f"({p.name}). Do not claim completion until a full verified Rattle build succeeds "
        "(no --unproved, proved=False, unauthorized axioms, or standalone AnTT checks)."
    )


def observe_terminal_command(
    session_id: str | None,
    command: str,
    output: str,
    *,
    exit_code: int | None = None,
    workdir: str | Path | None = None,
) -> str:
    """Inspect terminal execution for Rattle/AnTT verification and append hard gate status."""
    cmd = command or ""
    if not (_RATTLE_CMD_RE.search(cmd) or _RATTLE_EXT_RE.search(cmd)):
        return ""
    tracker = get_session_rattle_tracker(session_id)
    tracker.mark_required(project_dir=workdir)
    code = parse_exit_code(output) if exit_code is None else int(exit_code)
    result = tracker.record_verification(command=cmd, exit_code=code, output=output)
    if result.get("accepted"):
        rev = str(result.get("revision") or "")[:12]
        return f"\n[RATTLE_GATE_VERIFIED rev={rev}] Full Rattle verification succeeded."
    reason = result.get("reason") or "Verification failed."
    return (
        f"\n[RATTLE_GATE_REJECTED] {reason} "
        "Do NOT claim this Rattle task is formally verified until it passes cleanly."
    )


def build_rattle_activation_notice(
    *,
    user_text: str = "",
    session_id: str | None = None,
) -> str:
    """Return automatic Rattle/AnTT activation notice when the task involves formal verification."""
    tracker = get_session_rattle_tracker(session_id)
    triggered = is_rattle_task(user_text)
    if triggered:
        tracker.mark_required()
    if not (triggered or tracker.required):
        return ""
    gate = tracker.can_complete()
    status = "VERIFIED" if gate.get("ok") else f"REQUIRED ({gate.get('reason')})"
    return (
        "\n\n<rattle_runtime_gate>\n"
        f"Status: {status}\n"
        "Bundled skills: `rattle` and `antt` (built into Unsloth; call read_skill('rattle') and/or "
        "read_skill('antt') automatically when writing, checking, or fixing formal proofs — the user "
        "does not need to name them).\n"
        f"Local compiler: {RATTLE_COMPILER_PATH}\n"
        f"Local repo: {RATTLE_REPO_PATH}\n"
        "Hard acceptance rule: Never claim a Rattle program is formally verified unless a full verified "
        "Rattle build succeeds with exit code 0 and no --unproved, proved=False, unauthorized axioms, "
        "or standalone AnTT-only checks.\n"
        "</rattle_runtime_gate>"
    )
