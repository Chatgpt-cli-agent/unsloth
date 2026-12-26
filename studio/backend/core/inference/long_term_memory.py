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
from pathlib import Path
from typing import Any

_DEFAULT_DB_PATH = Path.home() / ".unsloth" / "studio" / "studio.db"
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


def build_long_term_memory_block(
    *,
    user_text: str = "",
    session_id: str | None = None,
    db_path: str | Path | None = None,
    max_chars: int = 2400,
) -> str:
    """Format a compact <long_term_memory> block for automatic prompt injection."""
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
    block = "<long_term_memory>\n" + "\n".join(lines) + "\n</long_term_memory>"
    if len(block) > max_chars + 400:
        block = block[: max_chars + 360] + "\n</long_term_memory>"
    return block
