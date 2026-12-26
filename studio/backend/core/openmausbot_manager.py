# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

"""Lifecycle and Unsloth-inference sync for the integrated OpenMausBot agent subsystem."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

import httpx

from loggers import get_logger

logger = get_logger(__name__)

_DEFAULT_OMB_PORT = 8799
_DEFAULT_UNSLOTH_INFERENCE_URL = "http://127.0.0.1:8889/v1"


def _resolve_repo_dir() -> Path:
    env = os.environ.get("UNSLOTH_OPENMAUSBOT_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / "Projects" / "OpenMausBot-reliability"


def _resolve_data_dir() -> Path:
    env = os.environ.get("UNSLOTH_OPENMAUSBOT_DATA_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".openmausbot"


def _resolve_port() -> int:
    raw = os.environ.get("UNSLOTH_OPENMAUSBOT_PORT", "").strip()
    if raw.isdigit():
        return int(raw)
    return _DEFAULT_OMB_PORT


def _find_node_binary() -> Optional[str]:
    for candidate in (
        shutil.which("node"),
        str(Path.home() / ".local/share/mise/installs/node/26.13.1/bin/node"),
        str(Path.home() / ".local/share/mise/installs/node/26.14.0/bin/node"),
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _read_unsloth_proxy_key() -> Optional[str]:
    """Read Unsloth's local OpenAI-compatible proxy API key without logging it."""
    auth_dir = Path.home() / ".unsloth" / "studio" / "auth"
    if not auth_dir.is_dir():
        return None
    for name in ("proxy_api_key", "api_key"):
        path = auth_dir / name
        if path.is_file():
            val = path.read_text(encoding="utf-8").strip()
            if val:
                return val
    return None


class OpenMausBotManager:
    """Supervises the integrated OpenMausBot autonomous agent server inside Unsloth Studio."""

    def __init__(self) -> None:
        self.repo_dir: Path = _resolve_repo_dir()
        self.data_dir: Path = _resolve_data_dir()
        self.port: int = _resolve_port()
        self.base_url: str = f"http://127.0.0.1:{self.port}"
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._attached_external: bool = False
        self._lock = asyncio.Lock()

    async def probe_health(self) -> Optional[dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"{self.base_url}/api/health")
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        return data
        except Exception:
            return None
        return None

    async def ensure_started(self) -> dict[str, Any]:
        """Attach to an already-running OpenMausBot or launch dist-server as a managed child."""
        async with self._lock:
            health = await self.probe_health()
            if health is not None:
                if self._proc is None:
                    self._attached_external = True
                return {"ok": True, "attached": self._attached_external, "health": health}

            server_entry = self.repo_dir / "dist-server" / "index.js"
            static_dir = self.repo_dir / "dist"
            node_bin = _find_node_binary()
            if not server_entry.is_file() or not static_dir.is_dir() or not node_bin:
                logger.warning(
                    "OpenMausBot subsystem unavailable (entry=%s, static=%s, node=%s)",
                    server_entry.is_file(),
                    static_dir.is_dir(),
                    bool(node_bin),
                )
                return {"ok": False, "reason": "OpenMausBot build artifacts or Node binary not found."}

            env = os.environ.copy()
            env["OMB_PORT"] = str(self.port)
            env["OMB_STATIC_DIR"] = str(static_dir)
            env["OMB_DEV_TRUST_LOCAL_BROWSER"] = "1"
            env["OMB_ALLOW_UNSLOTH_EMBED"] = "1"
            env["OPENMAUSBOT_DATA_DIR"] = str(self.data_dir)
            env["OMB_DESKTOP_PARENT"] = "1"

            log_dir = Path.home() / ".unsloth" / "studio" / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = open(log_dir / "openmausbot-subsystem.log", "ab")
            self._proc = subprocess.Popen(
                [node_bin, str(server_entry)],
                cwd=str(self.repo_dir),
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            self._attached_external = False

            for _ in range(30):
                await asyncio.sleep(0.25)
                health = await self.probe_health()
                if health is not None:
                    logger.info("OpenMausBot subsystem ready on %s (pid=%s)", self.base_url, self._proc.pid)
                    return {"ok": True, "attached": False, "health": health}
                if self._proc.poll() is not None:
                    break

            return {"ok": False, "reason": "OpenMausBot subsystem exited before passing health check."}

    def shutdown(self) -> None:
        """Stop only the OpenMausBot process spawned by Unsloth Studio."""
        if self._proc is None:
            return
        try:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
        except Exception as exc:
            logger.warning("OpenMausBot subsystem shutdown failed: %s", exc)
        finally:
            self._proc = None

    def read_saved_team(self) -> list[dict[str, Any]]:
        """Read the user's saved OpenMausBot bots metadata from ~/.openmausbot/bots.json."""
        bots_path = self.data_dir / "bots.json"
        if not bots_path.is_file():
            return []
        try:
            raw = json.loads(bots_path.read_text(encoding="utf-8"))
            items = raw if isinstance(raw, list) else raw.get("bots", [])
            return [
                {
                    "id": b.get("id"),
                    "name": b.get("name"),
                    "role": b.get("role") or b.get("title"),
                    "model": b.get("model"),
                    "instanceId": b.get("instanceId"),
                }
                for b in items
                if isinstance(b, dict)
            ]
        except Exception as exc:
            logger.warning("Could not read saved OpenMausBot team: %s", exc)
            return []

    def get_unsloth_provider_status(self) -> dict[str, Any]:
        """Inspect whether OpenMausBot's config.json has the local Unsloth provider wired."""
        cfg_path = self.data_dir / "config.json"
        if not cfg_path.is_file():
            return {"configured": False}
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            instances = cfg.get("instances") or {}
            for inst_id, inst in instances.items():
                if not isinstance(inst, dict):
                    continue
                if inst.get("displayName") == "Unsloth" or "unsloth" in inst_id.lower():
                    icfg = inst.get("config") or {}
                    return {
                        "configured": True,
                        "instanceId": inst_id,
                        "url": icfg.get("url") or _DEFAULT_UNSLOTH_INFERENCE_URL,
                        "managedModels": icfg.get("managedModels") or [],
                        "hasLocalAuth": bool(icfg.get("key") or _read_unsloth_proxy_key()),
                    }
        except Exception as exc:
            logger.warning("Could not inspect OpenMausBot Unsloth provider: %s", exc)
        return {"configured": False}

    def get_execution_policy(self) -> dict[str, Any]:
        """Read ~/.openmausbot/execution-policy.json with safe defaults."""
        default: dict[str, Any] = {
            "mode": "hybrid",
            "maxConcurrentLocal": 1,
            "maxConcurrentCloud": 3,
            "autoDelegation": True,
            "autoCloudFallback": False,
            "mainBotId": None,
        }
        policy_path = self.data_dir / "execution-policy.json"
        if not policy_path.is_file():
            return default
        try:
            raw = json.loads(policy_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return default
            mode = raw.get("mode")
            if mode not in ("local", "hybrid", "cloud"):
                mode = default["mode"]
            max_local = raw.get("maxConcurrentLocal", default["maxConcurrentLocal"])
            max_cloud = raw.get("maxConcurrentCloud", default["maxConcurrentCloud"])
            return {
                "mode": mode,
                "maxConcurrentLocal": max(1, min(8, int(max_local))),
                "maxConcurrentCloud": max(1, min(16, int(max_cloud))),
                "autoDelegation": bool(raw.get("autoDelegation", default["autoDelegation"])),
                "autoCloudFallback": bool(raw.get("autoCloudFallback", default["autoCloudFallback"])),
                "mainBotId": raw.get("mainBotId") if isinstance(raw.get("mainBotId"), str) else None,
            }
        except Exception as exc:
            logger.warning("Could not read execution-policy.json: %s", exc)
            return default

    def save_execution_policy(self, update: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist execution-policy.json so OpenMausBot picks it up live."""
        current = self.get_execution_policy()
        mode = update.get("mode", current["mode"])
        if mode not in ("local", "hybrid", "cloud"):
            mode = current["mode"]
        merged = {
            "mode": mode,
            "maxConcurrentLocal": max(1, min(8, int(update.get("maxConcurrentLocal", current["maxConcurrentLocal"])))),
            "maxConcurrentCloud": max(1, min(16, int(update.get("maxConcurrentCloud", current["maxConcurrentCloud"])))),
            "autoDelegation": bool(update.get("autoDelegation", current["autoDelegation"])),
            "autoCloudFallback": bool(update.get("autoCloudFallback", current["autoCloudFallback"])),
            "mainBotId": update.get("mainBotId", current["mainBotId"]),
        }
        self.data_dir.mkdir(parents=True, exist_ok=True)
        policy_path = self.data_dir / "execution-policy.json"
        policy_path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        return merged


openmausbot_manager = OpenMausBotManager()
