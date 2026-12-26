# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026-present the Unsloth AI Inc. team. All rights reserved. See /studio/LICENSE.AGPL-3.0

"""Offline local spell-check, suggestions, and persistent personal dictionary endpoints.

Uses local Hunspell/Enchant dictionaries with zero LLM/token/cloud usage, and protects
code blocks, inline code, URLs, file paths, CLI flags, env vars, and technical/agent names.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from utils.paths import studio_root

router = APIRouter(prefix="/api/spellcheck", tags=["spellcheck"])

# Built-in technical, model, and native agent terms never flagged as misspelled.
BUILTIN_TECH_WORDS: frozenset[str] = frozenset(
    {
        "unsloth", "sterling", "knox", "roman", "jade", "bishop", "sloane", "maya", "ledger",
        "koda", "opencode", "antigravity", "openmausbot", "qwen", "qwen3", "qwen4", "llama",
        "deepseek", "mistral", "gemma", "minimax", "gguf", "lora", "qlora", "dora", "bf16",
        "fp16", "fp8", "int8", "int4", "q8", "q4", "kv", "vram", "cuda", "rocm", "vulkan",
        "metal", "mlx", "onnx", "triton", "pytorch", "fastapi", "uvicorn", "sqlite", "tauri",
        "webkit", "webkitgtk", "wayland", "xwayland", "hyprland", "omarchy", "hunspell",
        "enchant", "aspell", "blender", "unity", "unreal", "mcp", "stdio", "sse", "json",
        "jsonl", "toml", "yaml", "tsx", "jsx", "css", "html", "cli", "api", "url", "urls",
        "sdk", "llm", "llms", "mtp", "rag", "tts", "stt", "whisper", "piper", "fbx", "glb",
        "gltf", "dds", "urp", "hdrp", "csg", "bvh", "urdf", "mep", "hvac", "cas", "pytest",
        "systemd", "pacman", "appimage", "repo", "worktree", "subagent", "subagents", "prefill",
        "tok", "toks", "refactor", "compaction", "compacted", "autocorrect", "spellcheck",
    }
)

# Protected spans that are never spell-checked (fenced code, inline code, URLs, paths, flags, env vars).
_PROTECTED_RE = re.compile(
    r"```[\s\S]*?```"
    r"|`[^`\n]+`"
    r"|https?://\S+"
    r"|file://\S+"
    r"|(?:~|\.{1,2})?/[\w./\-+]+"
    r"|[A-Za-z]:\\[\w.\\\-+]+"
    r"|\$[A-Za-z_][A-Za-z0-9_]*"
    r"|--?[A-Za-z0-9][\w-]*"
)
_WORD_RE = re.compile(r"\b[A-Za-z][A-Za-z']*\b")
_CAMEL_OR_ACRONYM_RE = re.compile(r"(?:[a-z][A-Z]|[A-Z]{2,})")

_DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "autocorrect": True,
    "language": "en_US",
    "custom_words": [],
}


def _config_path() -> Path:
    root = Path(studio_root())
    root.mkdir(parents=True, exist_ok=True)
    return root / "spellcheck_settings.json"


def _load_settings() -> dict[str, Any]:
    path = _config_path()
    if not path.is_file():
        return dict(_DEFAULT_SETTINGS)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return dict(_DEFAULT_SETTINGS)
        words = raw.get("custom_words")
        return {
            "enabled": bool(raw.get("enabled", True)),
            "autocorrect": bool(raw.get("autocorrect", True)),
            "language": str(raw.get("language") or "en_US"),
            "custom_words": sorted({str(w).strip() for w in (words or []) if str(w).strip()}),
        }
    except Exception:
        return dict(_DEFAULT_SETTINGS)


def _save_settings(data: dict[str, Any]) -> dict[str, Any]:
    clean = {
        "enabled": bool(data.get("enabled", True)),
        "autocorrect": bool(data.get("autocorrect", True)),
        "language": str(data.get("language") or "en_US"),
        "custom_words": sorted({str(w).strip() for w in (data.get("custom_words") or []) if str(w).strip()}),
    }
    _config_path().write_text(json.dumps(clean, indent=2), encoding="utf-8")
    return clean


def _available_languages() -> list[str]:
    if not shutil.which("enchant-lsmod-2"):
        return []
    try:
        out = subprocess.check_output(
            ["enchant-lsmod-2", "-list-dicts"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        )
        langs = sorted({line.split()[0].strip() for line in out.splitlines() if line.strip()})
        return langs
    except Exception:
        return []


def _mask_protected(text: str) -> str:
    return _PROTECTED_RE.sub(lambda m: " " * len(m.group(0)), text)


def _run_hunspell_check(words: list[str], language: str) -> dict[str, list[str]]:
    if not words or not shutil.which("hunspell"):
        return {}
    unique = list(dict.fromkeys(words))
    try:
        proc = subprocess.run(
            ["hunspell", "-a", "-d", language],
            input="\n".join(unique) + "\n",
            text=True,
            capture_output=True,
            timeout=5,
        )
    except Exception:
        return {}
    if proc.returncode != 0 and not proc.stdout:
        return {}
    results: dict[str, list[str]] = {}
    for line in proc.stdout.splitlines():
        if not line or line.startswith(("@", "*", "+", "-", "#")):
            if line.startswith("# "):
                parts = line.split()
                if len(parts) >= 2:
                    results[parts[1]] = []
            continue
        if line.startswith("& "):
            head, _, tail = line.partition(":")
            parts = head.split()
            if len(parts) >= 2:
                word = parts[1]
                suggestions = [s.strip() for s in tail.split(",") if s.strip()][:6]
                results[word] = suggestions
    return results


class SpellcheckSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    autocorrect: Optional[bool] = None
    language: Optional[str] = None
    custom_words: Optional[list[str]] = None


class SpellcheckCheckRequest(BaseModel):
    text: str = Field(..., max_length=50_000)
    language: Optional[str] = None


class SpellcheckWordRequest(BaseModel):
    word: str = Field(..., min_length=1, max_length=128)


@router.get("/settings")
def get_settings() -> dict[str, Any]:
    settings = _load_settings()
    return {
        **settings,
        "engine": "hunspell" if shutil.which("hunspell") else "none",
        "available_languages": _available_languages(),
        "builtin_tech_words_count": len(BUILTIN_TECH_WORDS),
    }


@router.put("/settings")
def update_settings(payload: SpellcheckSettingsUpdate) -> dict[str, Any]:
    current = _load_settings()
    if payload.enabled is not None:
        current["enabled"] = payload.enabled
    if payload.autocorrect is not None:
        current["autocorrect"] = payload.autocorrect
    if payload.language is not None and payload.language.strip():
        current["language"] = payload.language.strip()
    if payload.custom_words is not None:
        current["custom_words"] = payload.custom_words
    saved = _save_settings(current)
    return {
        **saved,
        "engine": "hunspell" if shutil.which("hunspell") else "none",
        "available_languages": _available_languages(),
    }


@router.post("/dictionary")
def add_dictionary_word(payload: SpellcheckWordRequest) -> dict[str, Any]:
    word = payload.word.strip()
    current = _load_settings()
    words = set(current.get("custom_words") or [])
    words.add(word)
    current["custom_words"] = sorted(words)
    return _save_settings(current)


@router.delete("/dictionary/{word}")
def remove_dictionary_word(word: str) -> dict[str, Any]:
    current = _load_settings()
    words = [w for w in (current.get("custom_words") or []) if w.lower() != word.strip().lower()]
    current["custom_words"] = words
    return _save_settings(current)


@router.post("/check")
def check_text(payload: SpellcheckCheckRequest) -> dict[str, Any]:
    settings = _load_settings()
    if not settings["enabled"]:
        return {"misspelled": [], "engine": "disabled"}
    lang = (payload.language or settings["language"] or "en_US").strip()
    custom_lower = {w.lower() for w in (settings.get("custom_words") or [])}
    masked = _mask_protected(payload.text)

    spans: list[tuple[str, int, int]] = []
    for match in _WORD_RE.finditer(masked):
        word = match.group(0)
        low = word.lower()
        if len(word) <= 1 or low in BUILTIN_TECH_WORDS or low in custom_lower:
            continue
        if _CAMEL_OR_ACRONYM_RE.search(word):
            continue
        spans.append((word, match.start(), match.end()))

    suggestions = _run_hunspell_check([w for w, _, _ in spans], lang)
    misspelled = [
        {"word": word, "start": start, "end": end, "suggestions": suggestions[word]}
        for word, start, end in spans
        if word in suggestions
    ]
    return {"misspelled": misspelled, "engine": "hunspell", "language": lang}
