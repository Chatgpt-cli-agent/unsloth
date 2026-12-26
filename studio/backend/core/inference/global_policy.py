# SPDX-License-Identifier: MIT
"""Authoritative global policy loader pointing directly at /home/thegrimreaper/AGENTS.md."""

from __future__ import annotations

from pathlib import Path

AUTHORITATIVE_POLICY_PATH = Path("/home/thegrimreaper/AGENTS.md")


def load_global_policy_notice() -> str:
    """Return a concise context header pointing every assistant/sub-agent to AGENTS.md.

    Never references ~/agent.md and avoids dumping unrelated project history into ordinary chats.
    """
    if not AUTHORITATIVE_POLICY_PATH.is_file():
        return ""
    return (
        "<global_policy>\n"
        f"Authoritative global operating policy: {AUTHORITATIVE_POLICY_PATH} (never ~/agent.md). "
        "Load project handoffs only when the current task requires them; do not load unrelated "
        "project history for simple greetings. "
        "Host home: /home/thegrimreaper (check absolute paths under /home/thegrimreaper if a "
        "sandboxed tool ever reports missing config or auth).\n"
        "</global_policy>"
    )
