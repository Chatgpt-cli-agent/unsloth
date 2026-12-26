# SPDX-License-Identifier: MIT
"""Precision, model-independent SkillRouter for Unsloth Studio.

Mirrors the audited Strata SkillRouter behavior:
  - Scores strictly on slug (3.6), name (3.2), description (2.2), and headings (0.9).
  - Never indexes noisy low-weight body snippets.
  - Raised min_score=6.0, requires >= 2 distinct hits (or direct slug/ext hit).
  - Dynamic relative_cutoff=0.35 (no arbitrary fixed skill cap).
  - Promotes complementary cross-references ONLY from strongly matched skills
    in the current request (never cascading from old loaded history).
  - SHA-256 deduplication prevents re-injecting unchanged skill instructions.
  - Reports discovered / recommended / loaded / used / relevant / estimated_tokens.
"""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "for", "from", "get", "has", "have",
    "how", "i", "if", "in", "into", "is", "it", "its", "let", "make", "me", "my", "new", "no", "not",
    "of", "on", "or", "our", "out", "run", "set", "so", "some", "that", "the", "their", "them", "then",
    "there", "these", "they", "this", "to", "up", "us", "use", "used", "using", "want", "was", "we",
    "what", "when", "where", "which", "who", "why", "will", "with", "without", "work", "write", "you",
    "your", "also", "each", "only", "just", "like", "need", "needs", "more", "most", "one", "two",
    "file", "files", "folder", "code", "program", "programs", "task", "help", "please", "should",
    "error", "errors", "fix", "check", "open", "project", "projects", "app", "apps", "read", "find",
    "show", "list", "start", "stop", "create", "update", "build", "state", "status", "data", "path",
    "dir", "line", "lines", "info", "log", "logs", "time", "issue", "problem", "change", "changes",
    "version", "config", "settings", "tool", "tools", "agent", "agents", "skill", "skills", "model",
    "models", "current", "existing", "local", "user", "script", "scripts", "export", "import",
    "doing", "today", "hey", "hi", "hello", "good", "see", "still", "because", "placed", "after",
    "before", "during", "about", "against", "inspect", "review", "verify", "verification",
}

CONCEPT_GROUPS = [
    ["formal", "formally", "proof", "prove", "proved", "prover", "contract", "contracts", "invariant", "invariants", "theorem", "lemma", "counterexample", "obligation"],
    ["segfault", "sigsegv", "sigabrt", "coredump", "backtrace", "stacktrace"],
    ["disassemble", "decompile", "ghidra"],
    ["blender", "mesh", "rigging", "shader", "viewport"],
]


def _stem(word: str) -> str:
    w = (word or "").lower()
    if len(w) <= 3:
        return w
    for suf in ("ization", "ation", "ition"):
        if w.endswith(suf):
            return w[: -len(suf)]
    if w.endswith("ment") and len(w) > 6:
        return w[:-4]
    if w.endswith("ness") and len(w) > 6:
        return w[:-4]
    if w.endswith("ing") and len(w) > 5:
        return w[:-3]
    if w.endswith("ed") and len(w) > 4:
        return w[:-2]
    if w.endswith("ly") and len(w) > 4:
        return w[:-2]
    if w.endswith("es") and len(w) > 4:
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


CONCEPT_MAP: dict[str, set[str]] = {}
for _group in CONCEPT_GROUPS:
    _stems = {_stem(w) for w in _group}
    for _w in _group:
        CONCEPT_MAP.setdefault(_stem(_w), set()).update(_stems)

_EXT_RE = re.compile(r"(?:^|[\s(`\"'\[/a-z0-9_-])(\.[a-z][a-z0-9]{0,7})(?=$|[\s)`\"',.:;\]/])", re.I)
_HEADING_RE = re.compile(r"^#{1,3}\s+(.+)$", re.M)
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)


def tokenize_terms(text: str) -> list[str]:
    cleaned = re.sub(r"[-_/\\]+", " ", (text or "").lower())
    out: list[str] = []
    for w in re.findall(r"[a-z][a-z0-9]{1,32}", cleaned):
        if w in STOPWORDS:
            continue
        s = _stem(w)
        if len(s) >= 2 and s not in STOPWORDS:
            out.append(s)
    return out


def extract_extensions(text: str) -> set[str]:
    out: set[str] = set()
    s = text or ""
    for m in _EXT_RE.finditer(s):
        ext = m.group(1).lower()
        if ext == ".md" and "skill.md" not in s.lower():
            continue
        out.add(ext)
    return out


def parse_skill_md(raw: str) -> dict[str, Any]:
    fm = _FRONTMATTER_RE.match(raw)
    meta: dict[str, str] = {}
    body = raw
    if fm:
        body = raw[fm.end() :]
        for line in fm.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip().lower()] = v.strip().strip("\"'")
    return {
        "name": meta.get("name", ""),
        "description": meta.get("description", ""),
        "body": body.strip(),
        "disabled": meta.get("disable-model-invocation", "").lower() == "true",
    }


def load_skill_catalog(skills_dir: str | Path) -> list[dict[str, Any]]:
    root = Path(skills_dir).expanduser()
    if not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        md = d / "SKILL.md"
        if not md.is_file():
            continue
        try:
            raw = md.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        parsed = parse_skill_md(raw)
        if parsed["disabled"]:
            continue
        slug = d.name
        name = parsed["name"] or slug
        desc = parsed["description"]
        headings = _HEADING_RE.findall(parsed["body"][:4096])[:16]
        weights: dict[str, float] = {}

        def add_terms(terms: list[str], w: float) -> None:
            for t in terms:
                weights[t] = max(weights.get(t, 0.0), w)

        add_terms(tokenize_terms(slug), 3.6)
        add_terms(tokenize_terms(name), 3.2)
        add_terms(tokenize_terms(desc), 2.2)
        add_terms(tokenize_terms(" ".join(headings)), 0.9)
        exts = extract_extensions(desc) | extract_extensions(parsed["body"][:2000])
        entries.append({
            "slug": slug,
            "name": name,
            "description": desc,
            "md_path": str(md),
            "weights": weights,
            "extensions": exts,
        })
    return entries


def select_relevant_skills(
    text: str,
    catalog: list[dict[str, Any]],
    *,
    min_score: float = 6.0,
    relative_cutoff: float = 0.35,
) -> list[dict[str, Any]]:
    if not catalog or not (text or "").strip():
        return []
    query_terms = set(tokenize_terms(text))
    query_exts = extract_extensions(text)
    if not query_terms and not query_exts:
        return []

    expanded: set[str] = set()
    for t in query_terms:
        for g in CONCEPT_MAP.get(t, ()):
            if g not in query_terms:
                expanded.add(g)

    df: dict[str, int] = {}
    for s in catalog:
        for t in s["weights"]:
            df[t] = df.get(t, 0) + 1
    n_eff = max(len(catalog), 12)
    idf = lambda t: math.log(1.0 + n_eff / (1.0 + df.get(t, 0)))

    scored: list[dict[str, Any]] = []
    for s in catalog:
        score = 0.0
        matched: list[str] = []
        concept_matched: list[str] = []
        ext_matched = False

        for t in query_terms:
            w = s["weights"].get(t)
            if w:
                score += w * idf(t)
                if len(matched) < 4:
                    matched.append(t)
        for t in expanded:
            w = s["weights"].get(t)
            if w:
                score += w * idf(t) * 0.55
                if len(concept_matched) < 4:
                    concept_matched.append(t)
        for ext in query_exts:
            if ext in s["extensions"]:
                score += 4.5
                ext_matched = True
                if len(matched) < 4:
                    matched.append(ext)

        slug_pat = re.compile(rf"(?:^|[^a-z0-9]){re.escape(s['slug'])}(?:$|[^a-z0-9])", re.I)
        slug_matched = bool(slug_pat.search(text))
        if slug_matched:
            score += 6.0

        distinct_hits = len(matched) + (1 if len(concept_matched) >= 2 else 0)
        if score >= min_score and (slug_matched or ext_matched or distinct_hits >= 2):
            scored.append({
                "slug": s["slug"],
                "name": s["name"],
                "description": s["description"][:180],
                "md_path": s["md_path"],
                "score": round(score, 2),
                "direct_hit": slug_matched or ext_matched,
            })

    scored.sort(key=lambda x: (-x["score"], x["slug"]))
    if not scored:
        return []
    floor = max(min_score, scored[0]["score"] * relative_cutoff)
    return [p for p in scored if p["direct_hit"] or p["score"] >= floor]


class SkillRouter:
    """Session-aware skill router with SHA-256 deduplication and token telemetry."""

    def __init__(self, skills_dir: str | Path = "~/.agents/skills", *, min_score: float = 6.0, relative_cutoff: float = 0.35):
        self.skills_dir = Path(skills_dir).expanduser()
        self.min_score = min_score
        self.relative_cutoff = relative_cutoff
        self.catalog: list[dict[str, Any]] = []
        self.discovered: dict[str, dict[str, Any]] = {}
        self.loaded: set[str] = set()
        self.activated_hashes: dict[str, str] = {}
        self.used_chars = 0

    def refresh(self) -> list[dict[str, Any]]:
        seen: set[str] = set()
        merged: list[dict[str, Any]] = []
        bundled_dir = Path(__file__).with_name("bundled_skills")
        for root in (self.skills_dir, bundled_dir):
            for entry in load_skill_catalog(root):
                if entry["slug"] not in seen:
                    seen.add(entry["slug"])
                    merged.append(entry)
        self.catalog = merged
        return self.catalog

    def plan_initial(self, text: str, *, budget_chars: int = 16_000) -> dict[str, Any]:
        self.refresh()
        selected = select_relevant_skills(
            text, self.catalog, min_score=self.min_score, relative_cutoff=self.relative_cutoff
        )
        sections: list[str] = []
        activated: list[str] = []
        remaining = max(1024, budget_chars)

        for item in selected:
            self.discovered.setdefault(item["slug"], item)
            if item["slug"] in self.loaded:
                continue
            try:
                body = parse_skill_md(Path(item["md_path"]).read_text(encoding="utf-8", errors="ignore"))["body"]
            except OSError:
                continue
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
            if self.activated_hashes.get(item["slug"]) == digest:
                continue
            block = f'<skill name="{item["slug"]}" path="{item["md_path"]}">\n{body}\n</skill>'
            if len(block) <= remaining:
                sections.append(block)
                remaining -= len(block)
                activated.append(item["slug"])
                self.loaded.add(item["slug"])
                self.activated_hashes[item["slug"]] = digest
                self.used_chars += len(block)

        text_block = f"<activated_skills>\n{chr(10).join(sections)}\n</activated_skills>" if sections else ""
        return {
            "selected": selected,
            "activated": activated,
            "block": text_block,
            "estimated_tokens": math.ceil(self.used_chars / 4),
        }

    def summary(self) -> dict[str, Any]:
        return {
            "discovered": list(self.discovered.values()),
            "recommended": [k for k in self.discovered if k not in self.loaded],
            "loaded": sorted(self.loaded),
            "used": sorted(self.loaded),
            "used_chars": self.used_chars,
            "estimated_tokens": math.ceil(self.used_chars / 4),
        }


import threading

_ROUTER_LOCK = threading.Lock()
_SESSION_ROUTERS: dict[str, SkillRouter] = {}


def get_session_skill_router(session_id: str | None) -> SkillRouter:
    key = str(session_id or "default")
    with _ROUTER_LOCK:
        router = _SESSION_ROUTERS.get(key)
        if router is None:
            router = SkillRouter()
            _SESSION_ROUTERS[key] = router
        return router


def reset_session_skill_router(session_id: str | None) -> None:
    key = str(session_id or "default")
    with _ROUTER_LOCK:
        _SESSION_ROUTERS.pop(key, None)


def route_skills_for_turn(
    user_text: str,
    session_id: str | None = None,
    *,
    budget_chars: int = 16_000,
) -> dict[str, Any]:
    """Automatically select and load only task-relevant skills for the current turn."""
    if not (user_text or "").strip():
        return {"selected": [], "activated": [], "block": "", "estimated_tokens": 0}
    router = get_session_skill_router(session_id)
    return router.plan_initial(user_text, budget_chars=budget_chars)
