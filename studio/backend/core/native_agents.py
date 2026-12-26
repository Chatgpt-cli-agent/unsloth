# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

"""Native agent & subagent registry inside Unsloth Studio.

Sterling is the native default principal engineering agent (replacing Koda).
Specialist agents (Knox, Roman, Jade, Bishop, Sloane, Maya, Ledger) operate as
editable, on-demand native subagents sharing Unsloth's single active inference
engine (with optional per-agent local/cloud model overrides).

No external OpenMausBot runtime or API dependency is used. On first initialization,
existing agent souls/roles may be seeded read-only from ~/.openmausbot/bots.json
into Unsloth's own persistent ~/.unsloth/studio/native_agents.json store.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

from utils.paths import studio_root

_LOCK = threading.RLock()
_DEFAULT_AGENT_SLUG = "sterling"

_FALLBACK_TEAM: list[dict[str, Any]] = [
    {
        "id": "sterling",
        "name": "Sterling",
        "role": "Principal Engineering Agent, Lead Architect & Team Coordinator",
        "description": (
            "Default main agent for Unsloth Studio. Performs engineering work independently, "
            "architects solutions, coordinates specialist subagents on demand, integrates results, "
            "and verifies completion."
        ),
        "instructions": (
            "You are Sterling, the principal engineering agent, lead architect, and team coordinator "
            "inside Unsloth Studio. Work autonomously on engineering tasks directly using your tools. "
            "Invoke specialist subagents dynamically only when their domain focus genuinely helps. "
            "Always remain responsible for integration, testing, and final verification."
        ),
        "is_default": True,
        "is_subagent": False,
        "enabled": True,
        "color": "#3b82f6",
        "model_override": None,
        "provider_override": None,
        "skills": [],
        "memory_enabled": True,
    },
    {
        "id": "knox",
        "name": "Knox",
        "role": "Software Engineer",
        "description": "Implementation, refactoring, debugging, backend/frontend code, and tests.",
        "instructions": "You are Knox, a focused software engineering specialist reporting to Sterling.",
        "is_default": False,
        "is_subagent": True,
        "enabled": True,
        "color": "#10b981",
        "model_override": None,
        "provider_override": None,
        "skills": [],
        "memory_enabled": True,
    },
    {
        "id": "roman",
        "name": "Roman",
        "role": "Unity and Advanced Engineering",
        "description": "Unity C#, engine architecture, rendering pipelines, physics, and performance.",
        "instructions": "You are Roman, the Unity and advanced systems engineering specialist reporting to Sterling.",
        "is_default": False,
        "is_subagent": True,
        "enabled": True,
        "color": "#8b5cf6",
        "model_override": None,
        "provider_override": None,
        "skills": [],
        "memory_enabled": True,
    },
    {
        "id": "jade",
        "name": "Jade",
        "role": "Sims 4 and Creative Systems",
        "description": "Sims 4 assets, CAS pipelines, creative systems, and simulation design.",
        "instructions": "You are Jade, the Sims 4 and creative systems specialist reporting to Sterling.",
        "is_default": False,
        "is_subagent": True,
        "enabled": True,
        "color": "#ec4899",
        "model_override": None,
        "provider_override": None,
        "skills": [],
        "memory_enabled": True,
    },
    {
        "id": "bishop",
        "name": "Bishop",
        "role": "Quality Assurance and Verification",
        "description": "Independent verification, regression testing, edge cases, and acceptance gates.",
        "instructions": "You are Bishop, the QA and verification specialist reporting to Sterling.",
        "is_default": False,
        "is_subagent": True,
        "enabled": True,
        "color": "#f59e0b",
        "model_override": None,
        "provider_override": None,
        "skills": [],
        "memory_enabled": True,
    },
    {
        "id": "sloane",
        "name": "Sloane",
        "role": "Research and Intelligence",
        "description": "Technical research, documentation synthesis, benchmarks, and source audits.",
        "instructions": "You are Sloane, the research and technical intelligence specialist reporting to Sterling.",
        "is_default": False,
        "is_subagent": True,
        "enabled": True,
        "color": "#06b6d4",
        "model_override": None,
        "provider_override": None,
        "skills": [],
        "memory_enabled": True,
    },
    {
        "id": "maya",
        "name": "Maya",
        "role": "3D Modeling and Content Creation Specialist",
        "description": "Blender, 3D meshes, rigging, textures, PBR materials, and Meshy/asset pipelines.",
        "instructions": "You are Maya, the 3D modeling and content creation specialist reporting to Sterling.",
        "is_default": False,
        "is_subagent": True,
        "enabled": True,
        "color": "#f97316",
        "model_override": None,
        "provider_override": None,
        "skills": [],
        "memory_enabled": True,
    },
    {
        "id": "ledger",
        "name": "Ledger",
        "role": "Executive Project Advisor & Knowledge Manager",
        "description": "Continuity, project records, handoffs, architecture tracking, and prioritization.",
        "instructions": "You are Ledger, the project continuity and knowledge management specialist reporting to Sterling.",
        "is_default": False,
        "is_subagent": True,
        "enabled": True,
        "color": "#64748b",
        "model_override": None,
        "provider_override": None,
        "skills": [],
        "memory_enabled": True,
    },
]


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return slug or "agent"


def _store_path() -> Path:
    root = Path(studio_root())
    root.mkdir(parents=True, exist_ok=True)
    return root / "native_agents.json"


def _seed_from_openmausbot() -> list[dict[str, Any]]:
    """One-time read-only import of existing bot souls/roles from ~/.openmausbot/bots.json.
    Never mutates or depends on OpenMausBot after seeding."""
    bots_path = Path.home() / ".openmausbot" / "bots.json"
    by_id: dict[str, dict[str, Any]] = {a["id"]: dict(a) for a in _FALLBACK_TEAM}
    if not bots_path.is_file():
        return list(by_id.values())
    try:
        raw = json.loads(bots_path.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else raw.get("bots", [])
        for bot in items:
            if not isinstance(bot, dict):
                continue
            name = str(bot.get("name") or "").strip()
            if not name:
                continue
            slug = _slugify(name)
            existing = by_id.get(slug, {})
            soul = str(bot.get("soul") or "").strip()
            if soul:
                # Strip legacy OpenMausBot "Your initial model is ..." lines so agent identities
                # remain completely model-agnostic inside Unsloth.
                soul = "\n".join(
                    line for line in soul.splitlines()
                    if "your initial model is" not in line.lower()
                ).strip()
            role = str(bot.get("role") or bot.get("title") or existing.get("role") or "").strip()
            desc = str(bot.get("description") or existing.get("description") or "").strip()
            is_sterling = slug == _DEFAULT_AGENT_SLUG
            by_id[slug] = {
                "id": slug,
                "name": name,
                "role": (
                    "Principal Engineering Agent, Lead Architect & Team Coordinator"
                    if is_sterling
                    else role or existing.get("role") or "Specialist Subagent"
                ),
                "description": desc or existing.get("description") or "",
                "instructions": soul or existing.get("instructions") or f"You are {name}.",
                "is_default": is_sterling,
                "is_subagent": not is_sterling,
                "enabled": True,
                "color": str(bot.get("color") or existing.get("color") or "#3b82f6"),
                # Default to shared active Unsloth inference engine (no duplicate model loads).
                "model_override": None,
                "provider_override": None,
                "skills": list(existing.get("skills") or []),
                "memory_enabled": True,
                "migrated_from_id": bot.get("id"),
            }
    except Exception:
        pass
    # Keep Sterling first, then remaining specialists alphabetically or in canonical order.
    order = ["sterling", "knox", "roman", "jade", "bishop", "sloane", "maya", "ledger"]
    ordered = [by_id.pop(k) for k in order if k in by_id]
    ordered.extend(by_id.values())
    return ordered


def _load_store() -> dict[str, Any]:
    with _LOCK:
        path = _store_path()
        if not path.is_file():
            seeded = {
                "version": 1,
                "default_agent_id": _DEFAULT_AGENT_SLUG,
                "shared_inference": True,
                "updated_at": int(time.time()),
                "agents": _seed_from_openmausbot(),
            }
            path.write_text(json.dumps(seeded, indent=2), encoding="utf-8")
            return seeded
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("agents"), list):
                return data
        except Exception:
            pass
        fallback = {
            "version": 1,
            "default_agent_id": _DEFAULT_AGENT_SLUG,
            "shared_inference": True,
            "updated_at": int(time.time()),
            "agents": _seed_from_openmausbot(),
        }
        return fallback


def _save_store(data: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        data["updated_at"] = int(time.time())
        _store_path().write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data


def list_agents(*, include_disabled: bool = True) -> dict[str, Any]:
    store = _load_store()
    agents = store.get("agents") or []
    if not include_disabled:
        agents = [a for a in agents if a.get("enabled", True)]
    return {
        "default_agent_id": store.get("default_agent_id") or _DEFAULT_AGENT_SLUG,
        "shared_inference": bool(store.get("shared_inference", True)),
        "scheduler": get_scheduler_settings(),
        "agents": agents,
        "runtime": "native",
        "external_dependency": False,
    }


def get_scheduler_settings() -> dict[str, Any]:
    """Configurable local/cloud concurrency settings (never auto-falls back to paid cloud)."""
    store = _load_store()
    raw = store.get("scheduler") if isinstance(store.get("scheduler"), dict) else {}
    return {
        "max_concurrent_local": max(1, min(4, int(raw.get("max_concurrent_local", 1)))),
        "max_concurrent_cloud": max(1, min(16, int(raw.get("max_concurrent_cloud", 4)))),
        "local_acquire_timeout_s": max(5.0, min(600.0, float(raw.get("local_acquire_timeout_s", 120.0)))),
        "auto_cloud_fallback": False,
    }


def update_scheduler_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Persist scheduler concurrency settings; auto_cloud_fallback stays False to prevent surprise billing."""
    with _LOCK:
        store = _load_store()
        current = get_scheduler_settings()
        if patch.get("max_concurrent_local") is not None:
            current["max_concurrent_local"] = max(1, min(4, int(patch["max_concurrent_local"])))
        if patch.get("max_concurrent_cloud") is not None:
            current["max_concurrent_cloud"] = max(1, min(16, int(patch["max_concurrent_cloud"])))
        if patch.get("local_acquire_timeout_s") is not None:
            current["local_acquire_timeout_s"] = max(5.0, min(600.0, float(patch["local_acquire_timeout_s"])))
        current["auto_cloud_fallback"] = False
        store["scheduler"] = current
        _save_store(store)
        return current


def get_agent(agent_id: str) -> Optional[dict[str, Any]]:
    slug = _slugify(agent_id)
    for agent in _load_store().get("agents") or []:
        if agent.get("id") == slug:
            return dict(agent)
    return None


def get_default_agent() -> dict[str, Any]:
    store = _load_store()
    default_id = str(store.get("default_agent_id") or _DEFAULT_AGENT_SLUG)
    for agent in store.get("agents") or []:
        if agent.get("id") == default_id:
            return dict(agent)
    agents = store.get("agents") or []
    if agents:
        return dict(agents[0])
    return dict(_FALLBACK_TEAM[0])


def upsert_agent(agent_data: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        store = _load_store()
        agents = list(store.get("agents") or [])
        raw_id = str(agent_data.get("id") or agent_data.get("name") or "").strip()
        slug = _slugify(raw_id)
        existing_idx = next((i for i, a in enumerate(agents) if a.get("id") == slug), None)
        base = dict(agents[existing_idx]) if existing_idx is not None else {
            "id": slug,
            "name": str(agent_data.get("name") or slug.title()),
            "role": "Specialist Subagent",
            "description": "",
            "instructions": "",
            "is_default": False,
            "is_subagent": True,
            "enabled": True,
            "color": "#3b82f6",
            "model_override": None,
            "provider_override": None,
            "skills": [],
            "memory_enabled": True,
        }
        for field in (
            "name", "role", "description", "instructions", "enabled", "color",
            "model_override", "provider_override", "skills", "memory_enabled", "is_subagent",
        ):
            if field in agent_data:
                base[field] = agent_data[field]
        base["id"] = slug
        if agent_data.get("is_default") is True:
            for item in agents:
                item["is_default"] = False
            base["is_default"] = True
            base["is_subagent"] = False
            store["default_agent_id"] = slug
        if existing_idx is not None:
            agents[existing_idx] = base
        else:
            agents.append(base)
        store["agents"] = agents
        _save_store(store)
        return base


def delete_agent(agent_id: str) -> bool:
    slug = _slugify(agent_id)
    with _LOCK:
        store = _load_store()
        agents = list(store.get("agents") or [])
        remaining = [a for a in agents if a.get("id") != slug]
        if len(remaining) == len(agents):
            return False
        store["agents"] = remaining
        if store.get("default_agent_id") == slug and remaining:
            remaining[0]["is_default"] = True
            store["default_agent_id"] = remaining[0]["id"]
        _save_store(store)
        return True


def set_default_agent(agent_id: str) -> Optional[dict[str, Any]]:
    slug = _slugify(agent_id)
    with _LOCK:
        store = _load_store()
        target = None
        for agent in store.get("agents") or []:
            is_target = agent.get("id") == slug
            agent["is_default"] = is_target
            if is_target:
                agent["is_subagent"] = False
                target = dict(agent)
        if target is None:
            return None
        store["default_agent_id"] = slug
        _save_store(store)
        return target


def build_agent_system_prompt(agent_id: Optional[str] = None, *, include_team_roster: bool = True) -> str:
    """Build the native system prompt for Sterling (default) or a specialist subagent."""
    agent = get_agent(agent_id) if agent_id else get_default_agent()
    if agent is None:
        agent = get_default_agent()
    parts = [
        f"You are {agent.get('name', 'Sterling')} ({agent.get('role', 'Principal Engineering Agent')}).",
    ]
    instructions = str(agent.get("instructions") or "").strip()
    if instructions:
        parts.append(instructions)
    if include_team_roster and not agent.get("is_subagent"):
        subs = [
            a for a in (_load_store().get("agents") or [])
            if a.get("enabled", True) and a.get("id") != agent.get("id")
        ]
        if subs:
            roster = "\n".join(
                f"- {s['name']} (`{s['id']}`): {s.get('role', '')}"
                + (f" — {s['description']}" if s.get("description") else "")
                for s in subs
            )
            parts.append(
                "On-demand specialist subagents available under your coordination "
                "(shared inference engine, zero duplicate model loads; invoke only when helpful, "
                "and remain responsible for integration and verification):\n" + roster
            )
    return "\n\n".join(parts)
