# SPDX-License-Identifier: MIT
"""Persistent task acceptance tracking and duplicate unchanged file-read guard."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VALID_STATES = {"pending", "completed", "verified", "blocked"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskAcceptanceTracker:
    """Persists requested objective and requirement states across compaction & restarts."""

    def __init__(self, data_dir: str | Path, chat_id: str) -> None:
        safe_id = "".join(c if c.isalnum() or c in "_-" else "_" for c in (chat_id or "default"))
        self.dir = Path(data_dir) / "acceptance"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{safe_id}.json"
        self.state = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"objective": "", "items": [], "updated_at": None}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return {
                "objective": str(data.get("objective", "")),
                "items": list(data.get("items", [])),
                "updated_at": data.get("updated_at"),
            }
        except Exception:
            return {"objective": "", "items": [], "updated_at": None}

    def _save(self) -> None:
        self.state["updated_at"] = _now_iso()
        self.path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def record_objective(self, text: str) -> None:
        clean = (text or "").strip()
        if clean and not self.state["objective"]:
            self.state["objective"] = clean[:1200]
            self._save()

    def upsert_item(self, item_id: str, label: str, *, status: str = "pending", evidence: str = "", blocker: str = "") -> dict[str, Any]:
        safe_status = status if status in VALID_STATES else "pending"
        entry = {
            "id": str(item_id)[:80],
            "label": str(label)[:240],
            "status": safe_status,
            "evidence": str(evidence)[:400],
            "blocker": str(blocker)[:300],
            "updated_at": _now_iso(),
        }
        for i, cur in enumerate(self.state["items"]):
            if cur.get("id") == entry["id"]:
                self.state["items"][i] = entry
                self._save()
                return entry
        self.state["items"].append(entry)
        self._save()
        return entry

    def can_complete(self) -> dict[str, Any]:
        unresolved = [i for i in self.state["items"] if i.get("status") == "pending"]
        return {"ok": len(unresolved) == 0, "unresolved_count": len(unresolved), "unresolved": unresolved}

    def format_context_block(self) -> str:
        if not self.state["objective"] and not self.state["items"]:
            return ""
        lines: list[str] = []
        if self.state["objective"]:
            lines.append(f"Objective: {self.state['objective'][:400]}")
        for item in self.state["items"]:
            extra = f" (blocker: {item['blocker']})" if item["status"] == "blocked" and item.get("blocker") else (
                f" (evidence: {item['evidence']})" if item.get("evidence") else ""
            )
            lines.append(f"- [{item['status']}] {item['label']}{extra}")
        gate = self.can_complete()
        if not gate["ok"]:
            lines.append(f"Acceptance status: {gate['unresolved_count']} mandatory item(s) remain pending.")
        return "<task_acceptance>\n" + "\n".join(lines) + "\n</task_acceptance>"


class DuplicateReadGuard:
    """Detects repeated reads of unchanged files with no intervening edit."""

    def __init__(self, threshold: int = 3) -> None:
        self.threshold = threshold
        self.version = 0
        self.reads: dict[str, tuple[int, int]] = {}

    def record_edit(self) -> None:
        self.version += 1
        self.reads.clear()

    def record_read(self, file_path: str) -> str | None:
        p = str(file_path or "").strip()
        if not p:
            return None
        count, ver = self.reads.get(p, (0, self.version))
        count = count + 1 if ver == self.version else 1
        self.reads[p] = (count, self.version)
        if count >= self.threshold:
            return (
                f'Duplicate read detected: "{p}" was already read {count} times '
                "with no intervening edit. Reuse findings already in context."
            )
        return None
