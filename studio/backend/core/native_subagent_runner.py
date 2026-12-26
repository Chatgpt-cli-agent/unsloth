# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

"""Native on-demand subagent execution engine inside Unsloth Studio.

Runs real tool-using specialist subagents (Knox, Roman, Jade, Bishop, Sloane, Maya, Ledger,
or any user-created agent) sharing Unsloth's single active inference engine — zero duplicate
model loads, zero GPU contention, and zero external OpenMausBot dependency.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import time
import uuid
from typing import Any, Optional

import httpx

from core import native_agents
from loggers import get_logger

logger = get_logger(__name__)

# Prevents recursive subagent-spawns-subagent storms.
_SUBAGENT_DEPTH: contextvars.ContextVar[int] = contextvars.ContextVar("unsloth_subagent_depth", default=0)
# Active request's inference route (local or cloud) so subagents inherit the user's currently
# selected provider and model dynamically without hard-coding or requiring a local model.
_ACTIVE_REQUEST_ROUTE: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "unsloth_active_request_route", default=None
)
# Resource-aware configurable scheduling: local and cloud concurrency are read from
# native_agents.get_scheduler_settings() and guarded with timed acquires to prevent deadlocks.
# Never auto-falls back to a paid cloud provider when local is busy or unavailable.
_SEM_LOCK = threading.Lock()
_LOCAL_LLM_SEMAPHORE = threading.BoundedSemaphore(1)
_LOCAL_SEM_LIMIT = 1
_CLOUD_LLM_SEMAPHORE = threading.BoundedSemaphore(4)
_CLOUD_SEM_LIMIT = 4


def _get_scheduler_semaphores() -> tuple[threading.BoundedSemaphore, threading.BoundedSemaphore, float]:
    global _LOCAL_LLM_SEMAPHORE, _LOCAL_SEM_LIMIT, _CLOUD_LLM_SEMAPHORE, _CLOUD_SEM_LIMIT
    cfg = native_agents.get_scheduler_settings()
    local_lim = int(cfg["max_concurrent_local"])
    cloud_lim = int(cfg["max_concurrent_cloud"])
    timeout_s = float(cfg["local_acquire_timeout_s"])
    with _SEM_LOCK:
        if local_lim != _LOCAL_SEM_LIMIT:
            _LOCAL_LLM_SEMAPHORE = threading.BoundedSemaphore(local_lim)
            _LOCAL_SEM_LIMIT = local_lim
        if cloud_lim != _CLOUD_SEM_LIMIT:
            _CLOUD_LLM_SEMAPHORE = threading.BoundedSemaphore(cloud_lim)
            _CLOUD_SEM_LIMIT = cloud_lim
        return _LOCAL_LLM_SEMAPHORE, _CLOUD_LLM_SEMAPHORE, timeout_s


def set_active_request_route(route: Optional[dict[str, Any]]) -> contextvars.Token:
    return _ACTIVE_REQUEST_ROUTE.set(route)


def reset_active_request_route(token: contextvars.Token) -> None:
    _ACTIVE_REQUEST_ROUTE.reset(token)


def get_active_request_route() -> Optional[dict[str, Any]]:
    route = _ACTIVE_REQUEST_ROUTE.get()
    return dict(route) if isinstance(route, dict) else None

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_RUNS: dict[str, dict[str, Any]] = {}
_RECENT_RUNS: list[dict[str, Any]] = []
_MAX_RECENT_RUNS = 50
_DEFAULT_MAX_ITERATIONS = 8
_SUBAGENT_TOOL_NAMES = frozenset(
    {
        "terminal",
        "python",
        "edit_file",
        "web_search",
        "search_knowledge_base",
        "search_conversation",
    }
)


def list_active_runs() -> list[dict[str, Any]]:
    with _ACTIVE_LOCK:
        return [dict(v) for v in _ACTIVE_RUNS.values()]


def list_recent_runs() -> list[dict[str, Any]]:
    with _ACTIVE_LOCK:
        return [dict(v) for v in reversed(_RECENT_RUNS)]


def _active_local_backend():
    """Return the currently loaded LlamaCppBackend instance, if any."""
    try:
        from routes.inference import get_llama_cpp_backend
        backend = get_llama_cpp_backend()
        if backend is not None and getattr(backend, "is_loaded", False):
            return backend
    except Exception:
        pass
    return None


def _subagent_tool_schemas() -> list[dict[str, Any]]:
    from core.inference import tools as tools_mod
    schemas = []
    for tool in getattr(tools_mod, "ALL_TOOLS", ()):
        fn = (tool or {}).get("function") if isinstance(tool, dict) else None
        name = (fn or {}).get("name") if isinstance(fn, dict) else None
        if name in _SUBAGENT_TOOL_NAMES:
            schemas.append(tool)
    return schemas


def _build_cloud_client_from_saved_provider(
    provider_id: str,
    *,
    model_override: Optional[str] = None,
) -> Optional[tuple[Any, str, dict[str, Any]]]:
    """Build an existing ExternalProviderClient from Unsloth's saved providers_db + credential_secrets."""
    try:
        from core.inference.external_provider import ExternalProviderClient
        from storage import credential_secrets, providers_db

        provider = providers_db.get_provider(provider_id)
        if provider is None:
            # Allow matching by provider_type or display_name for user-friendly overrides.
            for candidate in providers_db.list_providers():
                if (
                    str(candidate.get("id") or "").lower() == provider_id.lower()
                    or str(candidate.get("provider_type") or "").lower() == provider_id.lower()
                    or str(candidate.get("display_name") or "").lower() == provider_id.lower()
                ):
                    provider = candidate
                    break
        if provider is None:
            return None

        resolved_id = str(provider.get("id") or provider_id)
        api_key = credential_secrets.get_provider_api_key(resolved_id) or ""
        client = ExternalProviderClient(
            provider_type=str(provider.get("provider_type") or "custom"),
            base_url=str(provider.get("base_url") or ""),
            api_key=api_key,
            api_type=str(provider.get("api_type") or "chat_completions"),
            reasoning_config=provider.get("reasoning_config"),
            request_usage=bool(provider.get("request_usage", False)),
            extra_headers=provider.get("extra_headers"),
        )
        models = provider.get("models") or provider.get("enabled_models") or []
        model = str(model_override or (models[0] if models else "") or "").strip()
        if not model:
            return None
        return client, model, {"provider_id": resolved_id, "provider_type": client.provider_type}
    except Exception as exc:
        logger.warning("Could not construct cloud client for provider '%s': %s", provider_id, exc)
        return None


def _build_cloud_client_from_route(
    route: dict[str, Any],
    *,
    model_override: Optional[str] = None,
) -> Optional[tuple[Any, str, dict[str, Any]]]:
    """Reuse the active request's cloud provider/model route via existing ExternalProviderClient."""
    provider_id = route.get("provider_id")
    model = str(model_override or route.get("external_model") or route.get("model") or "").strip()
    if provider_id:
        built = _build_cloud_client_from_saved_provider(str(provider_id), model_override=model or None)
        if built is not None:
            return built
    base_url = str(route.get("base_url") or "").strip()
    provider_type = str(route.get("provider_type") or "custom").strip()
    api_key = str(route.get("api_key") or "").strip()
    if not base_url or not model:
        return None
    try:
        from core.inference.external_provider import ExternalProviderClient

        client = ExternalProviderClient(
            provider_type=provider_type,
            base_url=base_url,
            api_key=api_key,
            api_type=str(route.get("api_type") or "chat_completions"),
            reasoning_config=route.get("reasoning_config"),
            extra_headers=route.get("extra_headers"),
        )
        return client, model, {"provider_id": provider_id, "provider_type": provider_type}
    except Exception as exc:
        logger.warning("Could not construct cloud client from active route: %s", exc)
        return None


def _resolve_subagent_target(
    agent: dict[str, Any],
    active_route: Optional[dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Resolve whether this subagent runs on a shared local engine or a cloud provider.

    Priority:
      1. Explicit per-agent provider_override (mixed local/cloud execution).
      2. Explicit per-agent model_override (routed to active cloud provider if cloud is active,
         or matching `provider_id:model` saved provider).
      3. Inherit active request route (cloud-only works with NO local model loaded).
      4. Shared loaded local LlamaCppBackend (zero duplicate model loads).
    """
    provider_override = str(agent.get("provider_override") or "").strip() or None
    model_override = str(agent.get("model_override") or "").strip() or None

    # 1. Explicit provider override on the subagent.
    if provider_override:
        if provider_override.lower() == "local":
            backend = _active_local_backend()
            if backend is None:
                return None, (
                    f"Subagent '{agent['name']}' is overridden to 'local', "
                    "but no local model is currently loaded."
                )
            return {
                "kind": "local",
                "backend": backend,
                "model": model_override or getattr(backend, "model_path", None) or "shared-local-model",
                "shared_engine": model_override is None,
            }, None
        built = _build_cloud_client_from_saved_provider(provider_override, model_override=model_override)
        if built is None:
            return None, (
                f"Subagent '{agent['name']}' provider override '{provider_override}' "
                "could not be resolved to a configured cloud provider with a model."
            )
        client, model, meta = built
        return {
            "kind": "cloud",
            "client": client,
            "model": model,
            "provider_id": meta.get("provider_id"),
            "provider_type": meta.get("provider_type"),
            "shared_engine": False,
        }, None

    # 2. Explicit model_override formatted as provider_id:model or applied to active route.
    if model_override and ":" in model_override and active_route is None:
        prov_part, _, model_part = model_override.partition(":")
        built = _build_cloud_client_from_saved_provider(prov_part, model_override=model_part)
        if built is not None:
            client, model, meta = built
            return {
                "kind": "cloud",
                "client": client,
                "model": model,
                "provider_id": meta.get("provider_id"),
                "provider_type": meta.get("provider_type"),
                "shared_engine": False,
            }, None

    # 3. Inherit active cloud route (cloud-only operation requires NO local model!).
    if isinstance(active_route, dict) and active_route.get("kind") == "cloud":
        built = _build_cloud_client_from_route(active_route, model_override=model_override)
        if built is not None:
            client, model, meta = built
            return {
                "kind": "cloud",
                "client": client,
                "model": model,
                "provider_id": meta.get("provider_id"),
                "provider_type": meta.get("provider_type"),
                "shared_engine": model_override is None,
                "enable_thinking": active_route.get("enable_thinking"),
                "reasoning_effort": active_route.get("reasoning_effort"),
            }, None

    # 4. Shared active local model (zero duplicate weights).
    backend = _active_local_backend()
    if backend is not None:
        return {
            "kind": "local",
            "backend": backend,
            "model": model_override or getattr(backend, "model_path", None) or "shared-local-model",
            "shared_engine": model_override is None,
        }, None

    return None, (
        f"No active local model or cloud provider route is available to run '{agent['name']}'. "
        "Select a local or cloud model (or configure a provider override for this agent)."
    )


async def _collect_cloud_response(
    client: Any,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    max_tokens: int,
    temperature: float,
    enable_thinking: Optional[bool] = None,
    reasoning_effort: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> dict[str, Any]:
    """Consume ExternalProviderClient.stream_chat_completion into one OpenAI message dict."""
    content_parts: list[str] = []
    tool_acc: dict[int, dict[str, Any]] = {}

    async for line in client.stream_chat_completion(
        messages=messages,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        tools=tools or None,
        tool_choice="auto" if tools else None,
        enable_thinking=enable_thinking,
        reasoning_effort=reasoning_effort,
        thread_id=thread_id,
    ):
        raw = line.strip()
        if not raw.startswith("data:"):
            continue
        body = raw[5:].strip()
        if not body or body == "[DONE]":
            continue
        try:
            evt = json.loads(body)
        except Exception:
            continue
        if isinstance(evt, dict) and evt.get("error"):
            err = evt["error"]
            raise RuntimeError(err.get("message") if isinstance(err, dict) else str(err))
        for choice in evt.get("choices") or []:
            delta = choice.get("delta") or {}
            msg = choice.get("message") or {}
            text = delta.get("content") or msg.get("content")
            if isinstance(text, str) and text:
                content_parts.append(text)
            for tc in (delta.get("tool_calls") or msg.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                idx = int(tc.get("index", len(tool_acc)))
                entry = tool_acc.setdefault(
                    idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                )
                if tc.get("id"):
                    entry["id"] = str(tc["id"])
                fn = tc.get("function") or {}
                if fn.get("name"):
                    entry["function"]["name"] += str(fn["name"])
                if fn.get("arguments"):
                    entry["function"]["arguments"] += str(fn["arguments"])

    message: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
    if tool_acc:
        calls = []
        for _, entry in sorted(tool_acc.items()):
            if not entry["id"]:
                entry["id"] = f"sub_{uuid.uuid4().hex[:8]}"
            calls.append(entry)
        message["tool_calls"] = calls
    return {"choices": [{"message": message}]}


def _call_cloud_llm(
    target: dict[str, Any],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    max_tokens: int = 2048,
    temperature: float = 0.2,
    thread_id: Optional[str] = None,
) -> dict[str, Any]:
    _, cloud_sem, acquire_timeout = _get_scheduler_semaphores()
    if not cloud_sem.acquire(timeout=acquire_timeout):
        raise TimeoutError(
            f"Cloud concurrency limit reached; timed out waiting after {acquire_timeout:.0f}s."
        )
    try:
        return asyncio.run(
            _collect_cloud_response(
                target["client"],
                target["model"],
                messages,
                tools,
                max_tokens=max_tokens,
                temperature=temperature,
                enable_thinking=target.get("enable_thinking"),
                reasoning_effort=target.get("reasoning_effort"),
                thread_id=thread_id,
            )
        )
    finally:
        cloud_sem.release()


def _call_shared_local_llm(
    backend: Any,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    max_tokens: int = 2048,
    temperature: float = 0.2,
    timeout_s: float = 180.0,
) -> dict[str, Any]:
    """Call the already-loaded local llama-server directly — zero extra model weights.
    Uses a timed semaphore acquire so contention fails cleanly without deadlocking or
    auto-switching to a paid cloud provider."""
    url = f"{backend.base_url.rstrip('/')}/v1/chat/completions"
    headers = dict(getattr(backend, "_auth_headers", None) or {})
    headers["Content-Type"] = "application/json"
    payload: dict[str, Any] = {
        "messages": messages,
        "stream": False,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    local_sem, _, acquire_timeout = _get_scheduler_semaphores()
    if not local_sem.acquire(timeout=acquire_timeout):
        raise TimeoutError(
            f"Shared local inference engine is busy; timed out after {acquire_timeout:.0f}s "
            "(auto_cloud_fallback is disabled — no paid cloud request was made)."
        )
    try:
        with httpx.Client(
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            headers=headers,
            trust_env=False,
        ) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            return resp.json()
    finally:
        local_sem.release()


def _parse_tool_calls(message: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    parsed: list[tuple[str, str, dict[str, Any]]] = []
    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        fn = call.get("function") or {}
        name = str(fn.get("name") or "").strip()
        call_id = str(call.get("id") or f"sub_{uuid.uuid4().hex[:8]}")
        raw_args = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            if not isinstance(args, dict):
                args = {}
        except Exception:
            args = {}
        if name:
            parsed.append((call_id, name, args))
    return parsed


def run_subagent_task(
    agent_id: str,
    task: str,
    *,
    context: str = "",
    session_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    rag_scope: Optional[dict] = None,
    disable_sandbox: bool = False,
    cancel_event: Any = None,
    max_iterations: int = _DEFAULT_MAX_ITERATIONS,
    max_tokens: int = 2048,
    active_route: Optional[dict[str, Any]] = None,
) -> str:
    """Execute a real tool-using task on a native subagent (local, cloud, or mixed override)."""
    depth = _SUBAGENT_DEPTH.get()
    if depth >= 1:
        return (
            "Error: Subagents cannot recursively invoke other subagents. "
            "Complete the assigned task directly using your tools and return findings to Sterling."
        )

    agent = native_agents.get_agent(agent_id)
    if agent is None:
        available = [a["id"] for a in native_agents.list_agents(include_disabled=False)["agents"]]
        return (
            f"Error: Unknown subagent '{agent_id}'. "
            f"Available enabled agents: {', '.join(available)}."
        )
    if not agent.get("enabled", True):
        return f"Error: Subagent '{agent['name']}' ({agent['id']}) is currently disabled."

    route = active_route if active_route is not None else get_active_request_route()
    target, err = _resolve_subagent_target(agent, route)
    if target is None:
        return f"Error: {err}"

    run_id = f"subrun-{uuid.uuid4().hex[:10]}"
    t0 = time.time()
    is_cloud = target["kind"] == "cloud"
    engine_label = (
        f"cloud:{target.get('provider_type') or 'custom'}:{target['model']}"
        if is_cloud
        else ("shared local" if target["shared_engine"] else f"local:{target['model']}")
    )
    run_record: dict[str, Any] = {
        "run_id": run_id,
        "agent_id": agent["id"],
        "agent_name": agent["name"],
        "role": agent.get("role", ""),
        "task_preview": task.strip()[:200],
        "model": str(target["model"]),
        "provider_kind": target["kind"],
        "provider_id": target.get("provider_id"),
        "shared_engine": bool(target["shared_engine"]),
        "status": "running",
        "started_at": int(t0),
        "tools_used": [],
    }
    with _ACTIVE_LOCK:
        _ACTIVE_RUNS[run_id] = run_record

    token = _SUBAGENT_DEPTH.set(depth + 1)
    try:
        from core.inference import tools as tools_mod

        system_prompt = native_agents.build_agent_system_prompt(
            agent["id"], include_team_roster=False
        )
        system_prompt += (
            "\n\nYou are executing a focused task delegated by Sterling (the default main agent). "
            "Use your tools directly to gather evidence, perform real engineering work, and verify results. "
            "When finished, return a concise, factual report: what you did, exact file paths/commands, "
            "verified results, any errors, and any unfinished items."
        )
        user_content = task.strip()
        if context.strip():
            user_content = f"Context from Sterling:\n{context.strip()}\n\nAssigned task:\n{user_content}"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
        schemas = _subagent_tool_schemas()
        tool_log: list[dict[str, Any]] = []
        final_reply = ""

        for iteration in range(max(1, min(int(max_iterations), 12))):
            if cancel_event is not None and cancel_event.is_set():
                final_reply = "Subagent run cancelled by caller."
                run_record["status"] = "cancelled"
                break

            if is_cloud:
                resp = _call_cloud_llm(
                    target,
                    messages,
                    schemas,
                    max_tokens=max_tokens,
                    thread_id=thread_id,
                )
            else:
                resp = _call_shared_local_llm(
                    target["backend"],
                    messages,
                    schemas,
                    max_tokens=max_tokens,
                )
            choice = (resp.get("choices") or [{}])[0]
            assistant_msg = choice.get("message") or {}
            content_text = str(assistant_msg.get("content") or "").strip()
            tool_calls = _parse_tool_calls(assistant_msg)

            if not tool_calls:
                final_reply = content_text
                run_record["status"] = "completed"
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": assistant_msg.get("content") or "",
                    "tool_calls": assistant_msg.get("tool_calls") or [],
                }
            )
            for call_id, name, args in tool_calls:
                if cancel_event is not None and cancel_event.is_set():
                    break
                tc_t0 = time.time()
                try:
                    result = tools_mod.execute_tool(
                        name,
                        args,
                        cancel_event=cancel_event,
                        session_id=session_id,
                        thread_id=thread_id,
                        rag_scope=rag_scope,
                        disable_sandbox=disable_sandbox,
                    )
                    is_err = str(result or "")[:120].lower().startswith("error")
                except Exception as exc:
                    result = f"Error executing {name}: {exc}"
                    is_err = True
                dt = round(time.time() - tc_t0, 2)
                log_entry = {
                    "tool": name,
                    "duration_s": dt,
                    "result_chars": len(str(result or "")),
                    "error": is_err,
                }
                tool_log.append(log_entry)
                run_record["tools_used"] = list(tool_log)
                # Keep subagent working context crisp and bounded.
                trimmed = str(result or "")
                if len(trimmed) > 8000:
                    trimmed = trimmed[:4000] + "\n...[truncated]...\n" + trimmed[-3500:]
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": trimmed,
                    }
                )
        else:
            if not final_reply:
                final_reply = "Subagent reached its maximum iteration limit; partial work logged above."
            run_record["status"] = "max_iterations"

        elapsed = round(time.time() - t0, 2)
        run_record["elapsed_s"] = elapsed
        run_record["finished_at"] = int(time.time())
        tools_summary = (
            ", ".join(
                f"{t['tool']} ({t['duration_s']}s, {'err' if t['error'] else 'ok'})"
                for t in tool_log
            )
            if tool_log
            else "none"
        )
        return (
            f"=== Subagent Report: {agent['name']} ({agent.get('role', '')}) ===\n"
            f"Run ID: {run_id} | Status: {run_record['status']} | Elapsed: {elapsed}s | "
            f"Engine: {engine_label}\n"
            f"Tools executed ({len(tool_log)}): {tools_summary}\n\n"
            f"{final_reply or '(empty reply)'}\n"
            f"=== End Subagent Report ==="
        )
    except Exception as exc:
        logger.warning("Native subagent run %s failed: %s", run_id, exc, exc_info=True)
        run_record["status"] = "failed"
        run_record["error"] = str(exc)
        return f"Error running subagent '{agent['name']}': {exc}"
    finally:
        _SUBAGENT_DEPTH.reset(token)
        with _ACTIVE_LOCK:
            _ACTIVE_RUNS.pop(run_id, None)
            _RECENT_RUNS.append(dict(run_record))
            if len(_RECENT_RUNS) > _MAX_RECENT_RUNS:
                del _RECENT_RUNS[: len(_RECENT_RUNS) - _MAX_RECENT_RUNS]
