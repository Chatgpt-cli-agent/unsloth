# SPDX-License-Identifier: MIT
"""Tests for wired SkillRouter, TaskAcceptanceTracker, and DuplicateReadGuard."""

import tempfile
from pathlib import Path

from core.inference import skill_router as sr
from core.inference import task_acceptance as ta


def test_greeting_activates_zero_skills():
    sr.reset_session_skill_router("t-greet")
    res = sr.route_skills_for_turn("hey sterling how are you doing today", "t-greet")
    assert res["activated"] == []
    assert res["block"] == ""


def test_formal_verification_auto_activates_bundled_skills_and_dedupes():
    sr.reset_session_skill_router("t-formal")
    first = sr.route_skills_for_turn(
        "Write a formally verified function with mathematical proof and loop invariants",
        "t-formal",
    )
    assert any(name in first["activated"] for name in ("rattle", "antt"))
    assert "<activated_skills>" in first["block"]

    # Second call with same request must NOT re-inject unchanged instructions
    second = sr.route_skills_for_turn(
        "Write a formally verified function with mathematical proof and loop invariants",
        "t-formal",
    )
    assert second["activated"] == []
    assert second["block"] == ""


def test_task_acceptance_persists_across_restarts():
    with tempfile.TemporaryDirectory() as tmp:
        ta.reset_session_acceptance("t-acc")
        block = ta.build_acceptance_context(
            "t-acc",
            "Finish wiring SkillRouter and TaskAcceptance into Unsloth main loop",
            data_dir=tmp,
        )
        assert "<task_acceptance>" in block
        tracker = ta.get_session_acceptance("t-acc", data_dir=tmp)
        tracker.upsert_item("router", "Wire SkillRouter", status="pending")
        assert not tracker.can_complete()["ok"]

        # Simulate restart: clear in-memory cache and reload from disk
        ta.reset_session_acceptance("t-acc")
        reloaded = ta.get_session_acceptance("t-acc", data_dir=tmp)
        assert "SkillRouter" in reloaded.state["objective"]
        assert not reloaded.can_complete()["ok"]
        reloaded.upsert_item("router", "Wire SkillRouter", status="verified", evidence="pytest passed")
        assert reloaded.can_complete()["ok"]


def test_duplicate_read_guard_flags_and_resets_on_edit():
    guard = ta.DuplicateReadGuard(threshold=3)
    assert guard.record_read("foo.py") is None
    assert guard.record_read("foo.py") is None
    warn = guard.record_read("foo.py")
    assert warn is not None and "Duplicate read detected" in warn
    guard.record_edit()
    assert guard.record_read("foo.py") is None
