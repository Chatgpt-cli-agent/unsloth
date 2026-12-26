# SPDX-License-Identifier: MIT
"""Tests for built-in Rattle & AnTT integration in Unsloth Studio."""

from pathlib import Path
import tempfile

from core.inference import rattle_verification as rv
from core.inference import skills


def test_bundled_skills_exist_without_symlinks():
    bundled = Path(rv.__file__).with_name("bundled_skills")
    for name in ("rattle", "antt"):
        skill_dir = bundled / name
        assert skill_dir.is_dir(), f"Missing bundled skill dir: {skill_dir}"
        assert not skill_dir.is_symlink(), f"Skill must not be a symlink: {skill_dir}"
        assert (skill_dir / "SKILL.md").is_file()
        assert not (skill_dir / "SKILL.md").is_symlink()
        assert (skill_dir / "LICENSE").is_file()
        assert (skill_dir / "LOCAL_TOOLCHAIN.md").is_file()
    # Verify both bundled skills are enabled by default in Unsloth's own skills loader
    assert skills._default_enabled("bundled", "rattle") is True
    assert skills._default_enabled("bundled", "antt") is True
    assert skills._default_enabled("bundled", "unrelated-other-skill") is False
    discovered = {s["name"]: s for s in skills.list_skills()}
    if discovered:
        assert discovered["rattle"]["source"] == "bundled"
        assert discovered["rattle"]["enabled"] is True
        assert discovered["antt"]["source"] == "bundled"
        assert discovered["antt"]["enabled"] is True


def test_auto_detects_formal_verification_without_naming_rattle():
    rv.reset_session_rattle_tracker("t-auto")
    assert rv.is_rattle_task("Write a formally verified counter with loop invariants.")
    assert rv.is_rattle_task("Fix the proof obligation failure in budget.rt")
    assert not rv.is_rattle_task("What's the weather like today?")
    notice = rv.build_rattle_activation_notice(
        user_text="Build a formally verified budget calculator.",
        session_id="t-auto",
    )
    assert "<rattle_runtime_gate>" in notice
    assert "rattle" in notice and "antt" in notice
    assert rv.get_session_rattle_tracker("t-auto").required is True


def test_rejects_bypass_standalone_antt_and_nonzero_exit():
    rv.reset_session_rattle_tracker("t-gate")
    out = rv.observe_terminal_command(
        "t-gate",
        "rattle build --unproved",
        "ok",
        exit_code=0,
    )
    assert "[RATTLE_GATE_REJECTED]" in out
    assert not rv.get_session_rattle_tracker("t-gate").can_complete()["ok"]

    out = rv.observe_terminal_command(
        "t-gate",
        "antt check spec.antt",
        "ok",
        exit_code=0,
    )
    assert "[RATTLE_GATE_REJECTED]" in out
    assert "Standalone AnTT" in out

    out = rv.observe_terminal_command(
        "t-gate",
        "rattle build",
        "proof failed: counterexample x=-1",
        exit_code=1,
    )
    assert "[RATTLE_GATE_REJECTED]" in out
    assert not rv.get_session_rattle_tracker("t-gate").can_complete()["ok"]


def test_accepts_clean_build_and_invalidates_on_edit():
    rv.reset_session_rattle_tracker("t-rev")
    with tempfile.TemporaryDirectory() as tmp:
        rt = Path(tmp) / "main.rt"
        rt.write_text("fn ok() -> int { return 1; }\n")
        edit_note = rv.observe_file_edit("t-rev", rt)
        assert "[RATTLE_GATE_REQUIRED]" in edit_note
        assert not rv.get_session_rattle_tracker("t-rev").can_complete()["ok"]

        verify_note = rv.observe_terminal_command(
            "t-rev",
            "rattle build",
            "verified 1/1 obligations",
            exit_code=0,
            workdir=tmp,
        )
        assert "[RATTLE_GATE_VERIFIED" in verify_note
        assert rv.get_session_rattle_tracker("t-rev").can_complete()["ok"]

        # Modify source file after verification -> must invalidate!
        rt.write_text("fn ok() -> int { return 2; }\n")
        gate = rv.get_session_rattle_tracker("t-rev").can_complete()
        assert not gate["ok"]
        assert "changed after verification" in gate["reason"]
