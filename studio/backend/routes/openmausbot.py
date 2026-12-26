# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

"""API endpoints for the integrated OpenMausBot autonomous agent subsystem."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from auth.authentication import get_current_subject
from core.openmausbot_manager import openmausbot_manager

router = APIRouter(dependencies=[Depends(get_current_subject)])


class ExecutionPolicyUpdate(BaseModel):
    mode: Optional[Literal["local", "hybrid", "cloud"]] = None
    maxConcurrentLocal: Optional[int] = Field(default=None, ge=1, le=8)
    maxConcurrentCloud: Optional[int] = Field(default=None, ge=1, le=16)
    autoDelegation: Optional[bool] = None
    autoCloudFallback: Optional[bool] = None
    mainBotId: Optional[str] = None


@router.get("/status")
async def get_openmausbot_status():
    health = await openmausbot_manager.probe_health()
    team = openmausbot_manager.read_saved_team()
    unsloth_provider = openmausbot_manager.get_unsloth_provider_status()
    policy = openmausbot_manager.get_execution_policy()
    return {
        "running": health is not None,
        "attached": openmausbot_manager._attached_external,
        "url": openmausbot_manager.base_url,
        "port": openmausbot_manager.port,
        "dataDir": str(openmausbot_manager.data_dir),
        "version": (health or {}).get("version"),
        "botsCount": len(team),
        "bots": team,
        "unslothProvider": unsloth_provider,
        "policy": policy,
    }


@router.post("/start")
async def start_openmausbot_subsystem():
    result = await openmausbot_manager.ensure_started()
    return {
        **result,
        "url": openmausbot_manager.base_url,
        "port": openmausbot_manager.port,
    }


@router.get("/policy")
async def get_execution_policy():
    return openmausbot_manager.get_execution_policy()


@router.put("/policy")
async def update_execution_policy(body: ExecutionPolicyUpdate):
    payload = body.model_dump(exclude_none=True)
    if "mainBotId" in body.model_fields_set and body.mainBotId is None:
        payload["mainBotId"] = None
    return openmausbot_manager.save_execution_policy(payload)
