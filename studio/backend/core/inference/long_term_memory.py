# SPDX-License-Identifier: MIT
"""Cross-chat long-term memory recall backed by Unsloth Studio's existing studio.db.

Provides bounded, read-only continuity across separate chat sessions with zero
extra database, zero extra model/VRAM, and zero bloated transcript dumps:
  1. A compact digest of the 3 most recent prior threads (title + date + last exchange).
  2. Relevant-only keyword recall across prior chat text messages when the user asks
     a substantive question or references earlier work.
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

_DEFAULT_DB_PATH = Path.home() / ".unsloth" / "studio" / "studio.db"
_DEFAULT_ACCEPTANCE_DIR = Path.home() / ".unsloth" / "studio" / "acceptance"
_LAST_PRUNE_TS: float = 0.0
_PRUNE_INTERVAL_SECONDS = 86_400.0  # once per 24h
_CONTINUITY_RE = re.compile(
    r"\b(last\s+(?:chat|session|post|time|conversation|thread)|"
    r"remember|earlier|previous(?:ly)?|before|"
    r"where\s+did\s+we\s+leave\s+off|what\s+were\s+we\s+working\s+on|"
    r"continue\s+from|pick\s+up\s+where)\b",
    re.I,
)
_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "have", "what", "when", "where",
    "which", "your", "you", "about", "into", "just", "like", "know", "want", "need",
    "will", "would", "could", "should", "can", "are", "was", "were", "been", "being",
    "did", "does", "not", "but", "our", "out", "all", "any", "has", "had", "how", "why",
    "also", "more", "some", "them", "then", "than", "there", "here", "make", "take",
    "still", "chat", "session", "time", "work", "working", "last", "remember", "earlier",
})


def _extract_plain_text(content_json: str | None) -> str:
    """Extract only human-readable text parts (skip images, tool calls, reasoning)."""
    if not content_json:
        return ""
    try:
        parts = json.loads(content_json)
    except (ValueError, TypeError):
        return ""
    if isinstance(parts, str):
        return parts.strip()
    if not isinstance(parts, list):
        return ""
    out: list[str] = []
    for part in parts:
        if isinstance(part, dict) and part.get("type") == "text":
            t = str(part.get("text") or "").strip()
            if t:
                out.append(t)
    return " ".join(out)


def _one_line(text: str, limit: int = 180) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _format_ts(ms: int | float | None) -> str:
    if not ms:
        return ""
    try:
        dt = datetime.datetime.fromtimestamp(float(ms) / 1000.0)
        return dt.strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def _keywords(text: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for w in re.findall(r"[a-zA-Z0-9_.-]{4,32}", (text or "").lower()):
        if w in _STOPWORDS or w in seen or w.isdigit():
            continue
        seen.add(w)
        terms.append(w)
    return terms[:8]


def _connect_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
    except sqlite3.Error:
        return None


def recall_prior_chats(
    user_text: str = "",
    *,
    exclude_thread_id: str | None = None,
    db_path: str | Path | None = None,
    recent_limit: int = 3,
    match_limit: int = 4,
    max_chars: int = 2400,
) -> dict[str, Any]:
    """Return recent prior thread summaries + relevant keyword matches from studio.db."""
    path = Path(db_path) if db_path else _DEFAULT_DB_PATH
    con = _connect_ro(path)
    if con is None:
        return {"recent": [], "matches": []}
    try:
        cur = con.cursor()
        excl = str(exclude_thread_id or "")
        recent_rows = cur.execute(
            """
            SELECT id, title, updated_at, created_at
            FROM chat_threads
            WHERE archived = 0 AND id != ?
            ORDER BY COALESCE(updated_at, created_at) DESC
            LIMIT ?
            """,
            (excl, recent_limit),
        ).fetchall()

        recent: list[dict[str, str]] = []
        for tid, title, upd, crt in recent_rows:
            last_user = cur.execute(
                "SELECT content_json FROM chat_messages WHERE thread_id=? AND role='user' "
                "ORDER BY created_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
            last_asst = cur.execute(
                "SELECT content_json FROM chat_messages WHERE thread_id=? AND role='assistant' "
                "ORDER BY created_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
            u_txt = _one_line(_extract_plain_text(last_user[0] if last_user else ""), 120)
            a_txt = _one_line(_extract_plain_text(last_asst[0] if last_asst else ""), 160)
            recent.append({
                "thread_id": str(tid),
                "title": _one_line(str(title or "Untitled"), 80),
                "when": _format_ts(upd or crt),
                "last_user": u_txt,
                "last_assistant": a_txt,
            })

        matches: list[dict[str, str]] = []
        kws = _keywords(user_text)
        wants_recall = bool(_CONTINUITY_RE.search(user_text or "")) or len(kws) >= 1
        if wants_recall and kws:
            like_clauses = " OR ".join("LOWER(m.content_json) LIKE ?" for _ in kws)
            params: list[Any] = [excl, *[f"%{k}%" for k in kws]]
            rows = cur.execute(
                f"""
                SELECT m.thread_id, t.title, m.role, m.content_json, m.created_at
                FROM chat_messages m
                JOIN chat_threads t ON t.id = m.thread_id
                WHERE m.thread_id != ?
                  AND t.archived = 0
                  AND m.role IN ('user', 'assistant')
                  AND ({like_clauses})
                ORDER BY m.created_at DESC
                LIMIT 24
                """,
                params,
            ).fetchall()
            scored: list[tuple[int, int, dict[str, str]]] = []
            for tid, title, role, cjson, crt in rows:
                plain = _extract_plain_text(cjson)
                if not plain:
                    continue
                low = plain.lower()
                hits = sum(1 for k in kws if k in low)
                if hits == 0:
                    continue
                scored.append((
                    hits,
                    int(crt or 0),
                    {
                        "thread_id": str(tid),
                        "title": _one_line(str(title or "Untitled"), 60),
                        "role": str(role),
                        "when": _format_ts(crt),
                        "snippet": _one_line(plain, 220),
                    },
                ))
            scored.sort(key=lambda x: (-x[0], -x[1]))
            seen_snippets: set[str] = set()
            for _, _, item in scored:
                sig = item["snippet"][:80].lower()
                if sig in seen_snippets:
                    continue
                seen_snippets.add(sig)
                matches.append(item)
                if len(matches) >= match_limit:
                    break

        # Enforce character budget cleanly.
        total = 0
        kept_matches: list[dict[str, str]] = []
        for m in matches:
            est = len(m["title"]) + len(m["snippet"]) + 40
            if total + est > max_chars:
                break
            kept_matches.append(m)
            total += est
        return {"recent": recent, "matches": kept_matches}
    except sqlite3.Error:
        return {"recent": [], "matches": []}
    finally:
        con.close()


def prune_stale_acceptance_files(
    acceptance_dir: str | Path | None = None,
    *,
    exclude_session_id: str | None = None,
    max_age_days: int = 30,
    max_files: int = 200,
    force: bool = False,
) -> int:
    """Self-prune old acceptance JSON files so disk usage stays bounded forever.

    Never deletes chat threads, messages, or learned_memory.
    """
    global _LAST_PRUNE_TS
    now = time.time()
    if not force and (now - _LAST_PRUNE_TS) < _PRUNE_INTERVAL_SECONDS:
        return 0
    _LAST_PRUNE_TS = now

    root = Path(acceptance_dir) if acceptance_dir else _DEFAULT_ACCEPTANCE_DIR
    if not root.is_dir():
        return 0

    safe_excl = ""
    if exclude_session_id:
        safe_excl = "".join(c if c.isalnum() or c in "_-" else "_" for c in exclude_session_id) + ".json"

    cutoff = now - (max_age_days * 86_400)
    files: list[tuple[float, Path]] = []
    removed = 0
    for f in root.glob("*.json"):
        if f.name == safe_excl:
            continue
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        if mtime < cutoff:
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
        else:
            files.append((mtime, f))

    if len(files) > max_files:
        files.sort(key=lambda x: x[0])  # oldest first
        for _, f in files[: len(files) - max_files]:
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def build_long_term_memory_block(
    *,
    user_text: str = "",
    session_id: str | None = None,
    db_path: str | Path | None = None,
    max_chars: int = 2400,
) -> str:
    """Format a strictly bounded <long_term_memory> block and trigger daily cleanup."""
    if not session_id:
        return ""
    try:
        prune_stale_acceptance_files(exclude_session_id=session_id)
    except Exception:
        pass
    data = recall_prior_chats(
        user_text=user_text,
        exclude_thread_id=session_id,
        db_path=db_path,
        max_chars=max_chars,
    )
    if not data["recent"] and not data["matches"]:
        return ""
    lines = ["Prior cross-chat memory (read-only excerpts from earlier chats):"]
    if data["recent"]:
        lines.append("Recent threads:")
        for r in data["recent"]:
            parts = [f"- {r['title']} ({r['when']})"]
            if r["last_user"]:
                parts.append(f"user: {r['last_user']}")
            if r["last_assistant"]:
                parts.append(f"assistant: {r['last_assistant']}")
            lines.append(" | ".join(parts))
    if data["matches"]:
        lines.append("Relevant excerpts:")
        for m in data["matches"]:
            lines.append(f"- [{m['title']} · {m['role']} · {m['when']}] {m['snippet']}")
    open_tag = "<long_term_memory>\n"
    close_tag = "\n</long_term_memory>"
    body = "\n".join(lines)
    budget = max(64, max_chars - len(open_tag) - len(close_tag))
    if len(body) > budget:
        body = body[: budget - 1].rstrip() + "…"
    return f"{open_tag}{body}{close_tag}"
