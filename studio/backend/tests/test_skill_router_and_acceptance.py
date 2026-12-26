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


def test_objective_updates_and_extracts_explicit_items():
    with tempfile.TemporaryDirectory() as tmp:
        ta.reset_session_acceptance("t-update")
        ta.build_acceptance_context(
            "t-update",
            "had to start a new chat because the last one was too long",
            data_dir=tmp,
        )
        block = ta.build_acceptance_context(
            "t-update",
            "Please fix the auth refresh bug:\n- Update token expiry check\n- Add regression test",
            data_dir=tmp,
        )
        tracker = ta.get_session_acceptance("t-update", data_dir=tmp)
        # The objective follows the current task instead of freezing on turn 1.
        assert "fix the auth refresh bug" in tracker.state["objective"]
        # Bullets are NOT harvested as requirements: pasted reports would otherwise
        # become permanent pending items that nothing can ever resolve.
        assert tracker.state["items"] == []
        assert tracker.can_complete()["ok"]
        assert "mandatory item(s) remain pending" not in block


def test_all_chat_nudge_call_sites_pass_user_text_and_session_id():
    import ast

    inf_path = Path(__file__).resolve().parents[1] / "routes" / "inference.py"
    tree = ast.parse(inf_path.read_text(encoding="utf-8"))
    skipped_token_counters = {"_mlx_count_chat_tokens", "chat_count_tokens"}
    checked = 0

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.func_stack = []

        def visit_FunctionDef(self, node):
            self.func_stack.append(node.name)
            self.generic_visit(node)
            self.func_stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            nonlocal checked
            if isinstance(node.func, ast.Name) and node.func.id == "_build_tool_action_nudge":
                enclosing = self.func_stack[-1] if self.func_stack else ""
                if enclosing not in skipped_token_counters:
                    kws = {kw.arg for kw in node.keywords if kw.arg}
                    assert "user_text" in kws, f"{enclosing}:{node.lineno} missing user_text="
                    assert "session_id" in kws, f"{enclosing}:{node.lineno} missing session_id="
                    checked += 1
            self.generic_visit(node)

    Visitor().visit(tree)
    assert checked >= 6, f"Expected >= 6 wired chat call sites, found {checked}"


def test_bypass_env_preserves_owner_home_and_strips_secrets(monkeypatch):
    from core.inference import tools as tools_mod

    monkeypatch.setenv("HOME", "/home/thegrimreaper")
    monkeypatch.setenv("HF_TOKEN", "hf_should_be_stripped")
    monkeypatch.setattr(tools_mod, "is_owner_context", lambda: True)
    with tempfile.TemporaryDirectory() as tmp:
        env = tools_mod._build_bypass_env(tmp)
        assert env["HOME"] == "/home/thegrimreaper"
        assert "HF_TOKEN" not in env

    monkeypatch.setattr(tools_mod, "is_owner_context", lambda: False)
    with tempfile.TemporaryDirectory() as tmp:
        env = tools_mod._build_bypass_env(tmp)
        assert env["HOME"] == tmp
        assert "HF_TOKEN" not in env
