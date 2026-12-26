# SPDX-License-Identifier: MIT
"""Tests for cross-chat long-term memory recall and expanded learned_memory budget."""

import json
import sqlite3
import tempfile
from pathlib import Path

from core import chat_memory
from core.inference import long_term_memory as ltm


def _make_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE chat_threads (id TEXT PRIMARY KEY, title TEXT, archived INTEGER, created_at INTEGER, updated_at INTEGER)"
    )
    con.execute(
        "CREATE TABLE chat_messages (id TEXT PRIMARY KEY, thread_id TEXT, role TEXT, content_json TEXT, created_at INTEGER)"
    )
    con.execute("INSERT INTO chat_threads VALUES ('t1', 'Unity shader work', 0, 1000, 2000)")
    con.execute("INSERT INTO chat_threads VALUES ('t2', 'Rattle budget proof', 0, 3000, 4000)")
    con.execute("INSERT INTO chat_threads VALUES ('t_cur', 'Current chat', 0, 5000, 6000)")
    con.execute(
        "INSERT INTO chat_messages VALUES ('m1', 't1', 'user', ?, 1500)",
        (json.dumps([{"type": "text", "text": "Fix the emerald shader lighting bug in Unity"}]),),
    )
    con.execute(
        "INSERT INTO chat_messages VALUES ('m2', 't1', 'assistant', ?, 1600)",
        (json.dumps([
            {"type": "reasoning", "text": "internal thought should be ignored"},
            {"type": "text", "text": "Updated the normal map scale in EmeraldLit.shader"},
        ]),),
    )
    con.execute(
        "INSERT INTO chat_messages VALUES ('m3', 't2', 'user', ?, 3500)",
        (json.dumps([{"type": "text", "text": "Verify the budgetprobe contract without --unproved"}]),),
    )
    con.execute(
        "INSERT INTO chat_messages VALUES ('m4', 't_cur', 'user', ?, 5500)",
        (json.dumps([{"type": "text", "text": "Current message emerald shader"}]),),
    )
    con.commit()
    con.close()


def test_learned_memory_default_budget_expanded():
    assert chat_memory.DEFAULT_MAX_BYTES == 128 * 1024


def test_recalls_prior_threads_and_excludes_current_session():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "studio.db"
        _make_db(db)
        block = ltm.build_long_term_memory_block(
            user_text="What did we fix in the emerald shader earlier?",
            session_id="t_cur",
            db_path=db,
        )
        assert "<long_term_memory>" in block
        assert "Unity shader work" in block
        assert "EmeraldLit.shader" in block
        assert "internal thought should be ignored" not in block
        assert "Current chat" not in block
        assert "Current message emerald shader" not in block


def test_returns_empty_gracefully_when_db_missing():
    assert ltm.build_long_term_memory_block(user_text="hello", session_id="s1", db_path="/nonexistent/studio.db") == ""


def test_session_id_none_fails_closed():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "studio.db"
        _make_db(db)
        assert ltm.build_long_term_memory_block(user_text="emerald shader", session_id=None, db_path=db) == ""


def test_strict_max_chars_bound():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "studio.db"
        _make_db(db)
        block = ltm.build_long_term_memory_block(
            user_text="emerald shader budgetprobe",
            session_id="t_cur",
            db_path=db,
            max_chars=260,
        )
        assert block.startswith("<long_term_memory>\n")
        assert block.endswith("\n</long_term_memory>")
        assert len(block) <= 260


def test_prune_stale_acceptance_files_keeps_active_and_caps_count():
    import os
    import time

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        old_time = time.time() - (45 * 86_400)
        old_file = d / "old_chat.json"
        old_file.write_text("{}")
        os.utime(old_file, (old_time, old_time))

        active = d / "active_chat.json"
        active.write_text("{}")
        os.utime(active, (old_time, old_time))

        for i in range(4):
            p = d / f"recent_{i}.json"
            p.write_text("{}")
            os.utime(p, (time.time() - (4 - i) * 60, time.time() - (4 - i) * 60))

        removed = ltm.prune_stale_acceptance_files(
            d, exclude_session_id="active_chat", max_age_days=30, max_files=2, force=True
        )
        assert removed == 3  # old_chat + recent_0 + recent_1
        assert active.exists()
        assert not old_file.exists()
        assert (d / "recent_2.json").exists()
        assert (d / "recent_3.json").exists()


def test_long_term_memory_wired_in_inference():
    inf = (Path(__file__).resolve().parents[1] / "routes" / "inference.py").read_text(encoding="utf-8")
    assert "from core.inference.long_term_memory import build_long_term_memory_block" in inf
    assert "build_long_term_memory_block(user_text = user_text, session_id = session_id)" in inf
