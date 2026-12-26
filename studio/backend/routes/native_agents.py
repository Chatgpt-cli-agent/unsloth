# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

"""Native agent & subagent management API routes (no external OpenMausBot dependency)."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from core import native_agents

router = APIRouter(prefix="/api/agents", tags=["agents"])


class AgentPayload(BaseModel):
    id: Optional[str] = None
    name: str = Field(..., min_length=1, max_length=80)
    role: str = Field(default="Specialist Subagent", max_length=200)
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=20_000)
    enabled: bool = True
    is_default: bool = False
    is_subagent: bool = True
    color: str = "#3b82f6"
    model_override: Optional[str] = None
    provider_override: Optional[str] = None
    skills: list[str] = Field(default_factory=list)
    memory_enabled: bool = True


class DefaultAgentPayload(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=80)


class SchedulerPayload(BaseModel):
    max_concurrent_local: Optional[int] = Field(default=None, ge=1, le=4)
    max_concurrent_cloud: Optional[int] = Field(default=None, ge=1, le=16)
    local_acquire_timeout_s: Optional[float] = Field(default=None, ge=5.0, le=600.0)


@router.get("/scheduler")
def get_scheduler() -> dict[str, Any]:
    return native_agents.get_scheduler_settings()


@router.put("/scheduler")
def update_scheduler(payload: SchedulerPayload) -> dict[str, Any]:
    return native_agents.update_scheduler_settings(payload.model_dump())


@router.get("")
@router.get("/")
def get_agents(include_disabled: bool = True) -> dict[str, Any]:
    return native_agents.list_agents(include_disabled=include_disabled)


@router.get("/default")
def get_default() -> dict[str, Any]:
    agent = native_agents.get_default_agent()
    return {
        "agent": agent,
        "system_prompt": native_agents.build_agent_system_prompt(agent["id"]),
    }


@router.put("/default")
def set_default(payload: DefaultAgentPayload) -> dict[str, Any]:
    updated = native_agents.set_default_agent(payload.agent_id)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Agent '{payload.agent_id}' not found")
    return {"default_agent_id": updated["id"], "agent": updated}


@router.get("/runs")
def get_agent_runs() -> dict[str, Any]:
    from core import native_subagent_runner
    return {
        "active": native_subagent_runner.list_active_runs(),
        "recent": native_subagent_runner.list_recent_runs(),
    }


@router.get("/{agent_id}")
def get_one_agent(agent_id: str) -> dict[str, Any]:
    agent = native_agents.get_agent(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return agent


@router.post("")
@router.post("/")
def create_or_update_agent(payload: AgentPayload) -> dict[str, Any]:
    return native_agents.upsert_agent(payload.model_dump())


@router.put("/{agent_id}")
def update_agent(agent_id: str, payload: AgentPayload) -> dict[str, Any]:
    data = payload.model_dump()
    data["id"] = agent_id
    return native_agents.upsert_agent(data)


@router.delete("/{agent_id}")
def delete_agent(agent_id: str) -> dict[str, Any]:
    if not native_agents.delete_agent(agent_id):
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return {"deleted": True, "id": agent_id}
