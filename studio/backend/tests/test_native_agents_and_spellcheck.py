# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

"""Tests for native Sterling agent registry, offline Hunspell spellcheck, and thinking output budget."""

from __future__ import annotations

import pytest

from core import native_agents
from core.inference.runtime_context import thinking_aware_output_budget
from routes import spellcheck


class TestNativeAgents:
    def test_sterling_is_default_and_subagents_are_native(self, tmp_path, monkeypatch):
        monkeypatch.setattr(native_agents, "studio_root", lambda: tmp_path)
        listing = native_agents.list_agents()
        assert listing["runtime"] == "native"
        assert listing["external_dependency"] is False
        assert listing["shared_inference"] is True
        assert listing["default_agent_id"] == "sterling"

        names = {a["id"] for a in listing["agents"]}
        assert {"sterling", "knox", "roman", "jade", "bishop", "sloane", "maya", "ledger"} <= names
        default = native_agents.get_default_agent()
        assert default["id"] == "sterling"
        assert default["is_default"] is True
        assert default["model_override"] is None  # inherits shared active engine

        prompt = native_agents.build_agent_system_prompt()
        assert "Sterling" in prompt
        assert "Knox" in prompt
        assert "Bishop" in prompt

    def test_agents_are_fully_editable(self, tmp_path, monkeypatch):
        monkeypatch.setattr(native_agents, "studio_root", lambda: tmp_path)
        created = native_agents.upsert_agent(
            {"name": "Atlas", "role": "Infra", "instructions": "Handle infra.", "model_override": "qwen4"}
        )
        assert created["id"] == "atlas"
        assert created["model_override"] == "qwen4"
        updated = native_agents.set_default_agent("atlas")
        assert updated is not None and updated["is_default"] is True
        assert native_agents.get_default_agent()["id"] == "atlas"
        assert native_agents.delete_agent("atlas") is True
        assert native_agents.get_agent("atlas") is None


class TestSpellcheck:
    def test_protects_code_paths_urls_flags_and_tech_terms(self, tmp_path, monkeypatch):
        monkeypatch.setattr(spellcheck, "studio_root", lambda: tmp_path)
        payload = spellcheck.SpellcheckCheckRequest(
            text=(
                "Ask Sterling about Qwen4 GGUF at /home/user/proj/file_name.py "
                "using --max-tokens or `helo wrld` and https://example.com/wrld. "
                "This has a real mispelling: teh wrld."
            )
        )
        res = spellcheck.check_text(payload)
        flagged = {item["word"] for item in res["misspelled"]}
        assert "Sterling" not in flagged
        assert "Qwen4" not in flagged
        assert "GGUF" not in flagged
        assert "helo" not in flagged  # inside inline code
        assert "teh" in flagged or "wrld" in flagged

    def test_personal_dictionary_persists(self, tmp_path, monkeypatch):
        monkeypatch.setattr(spellcheck, "studio_root", lambda: tmp_path)
        spellcheck.add_dictionary_word(spellcheck.SpellcheckWordRequest(word="Zqxvara"))
        settings = spellcheck.get_settings()
        assert "Zqxvara" in settings["custom_words"]
        res = spellcheck.check_text(spellcheck.SpellcheckCheckRequest(text="Testing Zqxvara now."))
        assert all(item["word"] != "Zqxvara" for item in res["misspelled"])
        spellcheck.remove_dictionary_word("Zqxvara")
        assert "Zqxvara" not in spellcheck.get_settings()["custom_words"]


class TestThinkingOutputBudget:
    def test_widens_tight_cap_only_when_window_has_headroom(self):
        # On 53504 ctx with 10000 prompt, 768 is widened to 1792 (never disables thinking).
        assert thinking_aware_output_budget(53504, 10000, 768, thinking_enabled=True) == 1792
        # Generous explicit cap is respected untouched (just +headroom capped to window//4).
        assert thinking_aware_output_budget(53504, 10000, 16384, thinking_enabled=True) == 16384
        # Non-thinking passes through unchanged.
        assert thinking_aware_output_budget(53504, 10000, 768, thinking_enabled=False) == 768
        # Tight window never overflows free room.
        assert thinking_aware_output_budget(2048, 1800, 200, thinking_enabled=True) == 248


class _FakeCloudClient:
    def __init__(self, provider_type="openai", **kwargs):
        self.provider_type = provider_type
        self.calls = 0

    async def stream_chat_completion(self, *, messages, model, tools=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            # First step: emit a real streamed tool call delta.
            yield 'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"tc1","function":{"name":"terminal","arguments":"{\\"command\\":\\"echo cloud_ok\\"}"}}]}}]}\n'
            yield "data: [DONE]\n"
        else:
            # Second step: confirm tool output arrived and return final report.
            tool_outputs = [m["content"] for m in messages if m.get("role") == "tool"]
            text = f"Verified on {model}: {tool_outputs[0].strip() if tool_outputs else 'empty'}"
            yield f'data: {{"choices":[{{"delta":{{"content":{text!r}}}}}]}}\n'.replace("'", '"')
            yield "data: [DONE]\n"


class TestSubagentCloudAndMixedRouting:
    def test_cloud_only_subagent_inherits_active_cloud_route_without_local_model(
        self, tmp_path, monkeypatch
    ):
        from core import native_subagent_runner as runner

        monkeypatch.setattr(native_agents, "studio_root", lambda: tmp_path)
        monkeypatch.setattr(runner, "_active_local_backend", lambda: None)
        fake_client = _FakeCloudClient(provider_type="openai")
        monkeypatch.setattr(
            runner,
            "_build_cloud_client_from_route",
            lambda route, model_override=None: (
                fake_client,
                model_override or route.get("external_model") or route.get("model"),
                {"provider_id": route.get("provider_id"), "provider_type": "openai"},
            ),
        )
        from core.inference import tools as tools_mod

        monkeypatch.setattr(tools_mod, "execute_tool", lambda name, args, **kw: "cloud_ok\n")

        report = runner.run_subagent_task(
            "knox",
            "Run echo cloud_ok and confirm.",
            active_route={
                "kind": "cloud",
                "provider_id": "prov-cloud-1",
                "provider_type": "openai",
                "external_model": "gpt-test-cloud",
            },
        )
        assert "Status: completed" in report
        assert "Engine: cloud:openai:gpt-test-cloud" in report
        assert "terminal" in report
        assert "cloud_ok" in report
        runs = runner.list_recent_runs()
        assert runs[0]["provider_kind"] == "cloud"
        assert runs[0]["shared_engine"] is True

    def test_mixed_provider_override_routes_to_saved_provider(self, tmp_path, monkeypatch):
        from core import native_subagent_runner as runner

        monkeypatch.setattr(native_agents, "studio_root", lambda: tmp_path)
        native_agents.upsert_agent(
            {
                "id": "bishop",
                "name": "Bishop",
                "role": "QA",
                "provider_override": "prov-override",
                "model_override": "cloud-qa-model",
            }
        )
        fake_client = _FakeCloudClient(provider_type="anthropic")
        monkeypatch.setattr(
            runner,
            "_build_cloud_client_from_saved_provider",
            lambda pid, model_override=None: (
                fake_client,
                model_override or "cloud-qa-model",
                {"provider_id": pid, "provider_type": "anthropic"},
            ),
        )
        from core.inference import tools as tools_mod

        monkeypatch.setattr(tools_mod, "execute_tool", lambda name, args, **kw: "qa_pass\n")

        # Main route is local, but Bishop explicitly overrides to a cloud provider.
        report = runner.run_subagent_task(
            "bishop",
            "Verify QA pass.",
            active_route={"kind": "local", "model": "some-local-model"},
        )
        assert "Status: completed" in report
        assert "Engine: cloud:anthropic:cloud-qa-model" in report
        assert "qa_pass" in report

    def test_errors_clearly_when_neither_local_nor_cloud_available(self, tmp_path, monkeypatch):
        from core import native_subagent_runner as runner

        monkeypatch.setattr(native_agents, "studio_root", lambda: tmp_path)
        monkeypatch.setattr(runner, "_active_local_backend", lambda: None)
        report = runner.run_subagent_task("knox", "Check status.", active_route=None)
        assert report.startswith("Error:")
        assert "No active local model or cloud provider route" in report

    def test_configurable_concurrency_and_no_auto_cloud_fallback(self, tmp_path, monkeypatch):
        from core import native_subagent_runner as runner

        monkeypatch.setattr(native_agents, "studio_root", lambda: tmp_path)
        updated = native_agents.update_scheduler_settings(
            {
                "max_concurrent_local": 2,
                "max_concurrent_cloud": 6,
                "local_acquire_timeout_s": 5.0,
                "auto_cloud_fallback": True,  # must remain False
            }
        )
        assert updated["max_concurrent_local"] == 2
        assert updated["max_concurrent_cloud"] == 6
        assert updated["local_acquire_timeout_s"] == 5.0
        assert updated["auto_cloud_fallback"] is False
        local_sem, cloud_sem, timeout_s = runner._get_scheduler_semaphores()
        assert timeout_s == 5.0
        assert local_sem._initial_value == 2
        assert cloud_sem._initial_value == 6

    def test_nested_subagent_refused_without_deadlock(self, tmp_path, monkeypatch):
        from core import native_subagent_runner as runner

        monkeypatch.setattr(native_agents, "studio_root", lambda: tmp_path)
        tok = runner._SUBAGENT_DEPTH.set(1)
        try:
            report = runner.run_subagent_task("knox", "Nested task attempt.")
            assert report.startswith("Error:")
            assert "cannot recursively invoke" in report
        finally:
            runner._SUBAGENT_DEPTH.reset(tok)


