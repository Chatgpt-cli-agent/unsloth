#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Re-apply and verify Unsloth customizations after an update.

An Unsloth update replaces site-packages/studio with the released package and
re-installs `unsloth` from the new tag, so both trees this project customizes
are overwritten. This script puts the customizations back and proves it.

  python3 tools/custom/reapply.py --check    report only, no writes (exit 1 if anything missing)
  python3 tools/custom/reapply.py --apply    back up, re-apply, compile, report
  python3 tools/custom/reapply.py --verify   markers + live service + database only

Nothing here guesses. A patch is applied only when its anchor text is found
exactly once; otherwise it reports SKIPPED with the reason and the exit code
stays non-zero, so a human decides.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MANIFEST = Path(__file__).resolve().parent / "customizations.json"
# Absolute: Path.home() is rewritten inside Unsloth's sandbox to the session dir.
DB = Path("/home/thegrimreaper/.unsloth/studio/studio.db")

# Files that belong to the installed release. Copying a repo version over one of
# these replaces released upstream code with a different base and breaks imports.
# They are patched, never replaced.
RELEASE_OWNED = {
    "routes/inference.py",
    "core/inference/context_window.py",
    "core/inference/checkpoint.py",
    "core/inference/llama_cpp.py",
    "core/inference/runtime_context.py",
    "core/inference/tools.py",
    "core/inference/tool_facts.py",
    "main.py",
}



POLICY_ANCHOR_OLD = (
    '    return (\n'
    '        "Enabled Agent Skills are listed below. Use their descriptions to select one when "'
)
POLICY_ANCHOR_NEW = (
    '    from core.inference.global_policy import load_global_policy_notice\n'
    '    policy_prefix = load_global_policy_notice()\n'
    '    prefix = f"{policy_prefix}\\n\\n" if policy_prefix else ""\n'
    '    return (\n'
    '        prefix\n'
    '        + "Enabled Agent Skills are listed below. Use their descriptions to select one when "'
)

MJPEG_ANCHOR_OLD = (
    '        + scripts_tip\n'
    '        + " Skill allowed-tools metadata never overrides Unsloth tool permissions.\\n"'
)
MJPEG_ANCHOR_NEW = (
    '        + scripts_tip\n'
    '        + " Live desktop view (MJPEG) is available at http://127.0.0.1:28290/live via the "\n'
    '        "Unsloth Computer Use MCP server. For Rattle formal verification tasks, enforce full "\n'
    '        "verified builds (never --unproved, proved=False, or standalone AnTT checks)."\n'
    '        + " Skill allowed-tools metadata never overrides Unsloth tool permissions.\\n"'
)


def load_manifest() -> dict:
    return json.loads(MANIFEST.read_text())


def installed_backend(man: dict) -> Path:
    p = Path(man["installedBackendPath"])
    if not p.is_dir():
        sys.exit("FAIL installed backend not found: %s\n     Is Unsloth installed, and at that path?" % p)
    return p


def check_marker(backend: Path, marker: dict):
    if "table" in marker:
        if not DB.is_file():
            return False, "database missing: %s" % DB
        try:
            con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
            where = marker.get("where", "1=1")
            if "expectColumn" in marker:
                row = con.execute(
                    "SELECT %s FROM %s WHERE %s" % (marker["expectColumn"], marker["table"], where)
                ).fetchone()
                con.close()
                if row is None:
                    return False, "no row in %s where %s" % (marker["table"], where)
                ok = row[0] == marker["expectValue"]
                return ok, "%s.%s=%r (want %r)" % (marker["table"], marker["expectColumn"], row[0], marker["expectValue"])
            n = con.execute("SELECT COUNT(*) FROM %s WHERE %s" % (marker["table"], where)).fetchone()[0]
            con.close()
            want = marker.get("expectMinRows", 1)
            return n >= want, "%d row(s) in %s where %s (want >= %d)" % (n, marker["table"], where, want)
        except Exception as e:
            return False, "database error: %s" % e
    path = backend / marker["file"]
    if not path.is_file():
        return False, "missing file: %s" % marker["file"]
    if marker["pattern"] in path.read_text(errors="replace"):
        return True, "%s contains %r" % (marker["file"], marker["pattern"])
    return False, "%s does NOT contain %r" % (marker["file"], marker["pattern"])


def copy_new_files(backend: Path, cap: dict, dry: bool):
    out = []
    for rel in cap.get("files", []):
        # Patch-only targets must never be copied wholesale: the installed copy
        # carries upstream code this repo does not have.
        if rel.split("studio/backend/", 1)[-1] in RELEASE_OWNED:
            out.append("SKIPPED (release-owned, patch by hand) %s" % rel)
            continue
        src = REPO / rel
        if not src.is_file():
            out.append("MISSING IN REPO %s" % rel)
            continue
        tgt_rel = rel.split("studio/backend/", 1)[-1] if "studio/backend/" in rel else rel
        tgt = backend / tgt_rel
        if tgt.is_file() and tgt.read_bytes() == src.read_bytes():
            out.append("already current  %s" % tgt_rel)
            continue
        if dry:
            out.append("WOULD COPY       %s" % tgt_rel)
            continue
        tgt.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, tgt)
        out.append("copied           %s" % tgt_rel)
    return out


def patch_policy(backend: Path, dry: bool):
    target = backend / "routes" / "inference.py"
    if not target.is_file():
        return ["MISSING routes/inference.py"]
    text = target.read_text()
    out = []
    changed = False

    if "load_global_policy_notice" in text and "never --unproved" in text:
        return ["already patched"]

    if "load_global_policy_notice" not in text:
        n = text.count(POLICY_ANCHOR_OLD)
        if n != 1:
            out.append("SKIPPED policy insert: anchor found %d times (need exactly 1) -- upstream changed, review by hand" % n)
        elif dry:
            out.append("WOULD PATCH policy insert")
        else:
            text = text.replace(POLICY_ANCHOR_OLD, POLICY_ANCHOR_NEW, 1)
            changed = True
            out.append("patched policy insert")

    if "never --unproved" not in text:
        n = text.count(MJPEG_ANCHOR_OLD)
        if n != 1:
            out.append("SKIPPED mjpeg/rattle insert: anchor found %d times (need exactly 1) -- upstream changed, review by hand" % n)
        elif dry:
            out.append("WOULD PATCH mjpeg/rattle insert")
        else:
            text = text.replace(MJPEG_ANCHOR_OLD, MJPEG_ANCHOR_NEW, 1)
            changed = True
            out.append("patched mjpeg/rattle insert")

    if changed and not dry:
        backup = target.with_suffix(".py.bak-%s" % time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(target, backup)
        target.write_text(text)
        out.append("backup %s" % backup.name)
    return out


def compile_check(backend: Path):
    files = [
        "routes/inference.py",
        "core/inference/global_policy.py",
        "core/inference/rattle_verification.py",
        "core/inference/skill_router.py",
        "core/inference/task_acceptance.py",
    ]
    present = [str(backend / f) for f in files if (backend / f).is_file()]
    if not present:
        # editable install: the repo itself is the app
        present = [str(REPO / "studio" / "backend" / f) for f in files
                   if (REPO / "studio" / "backend" / f).is_file()]
    if not present:
        return False, "none of the customized modules are installed"
    cand = sorted(Path("/home/thegrimreaper/.unsloth/studio").glob("unsloth_studio/bin/python"))
    py = str(cand[0]) if cand else sys.executable
    r = subprocess.run([py, "-m", "py_compile", *present], capture_output=True, text=True)
    return r.returncode == 0, (r.stderr.strip() or "py_compile OK (%d files)" % len(present))


def service_check():
    try:
        st = subprocess.run(
            ["systemctl", "--user", "is-active", "unsloth-computer-use.service"],
            capture_output=True, text=True,
        ).stdout.strip()
    except Exception as e:
        return False, "systemctl unavailable: %s" % e
    try:
        out = subprocess.run(
            ["curl", "-s", "-m", "5", "http://127.0.0.1:28290/health"],
            capture_output=True, text=True,
        ).stdout.strip()
    except Exception as e:
        return False, "health check failed: %s" % e
    try:
        healthy = json.loads(out).get("ok") is True and json.loads(out).get("tools") == 32
    except Exception:
        healthy = False
    ok = st == "active" and healthy
    return ok, "service=%s health=%s" % (st, out or "<no response>")


def main() -> int:
    ap = argparse.ArgumentParser(description="Re-apply and verify Unsloth customizations.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true", help="report only, no writes")
    g.add_argument("--apply", action="store_true", help="back up and re-apply, then verify")
    g.add_argument("--verify", action="store_true", help="verify markers, service and database only")
    args = ap.parse_args()

    man = load_manifest()
    backend = installed_backend(man)
    dry = args.check
    problems = 0

    print("repo     %s" % REPO)
    print("backend  %s" % backend)
    print("mode     %s" % ("CHECK (no writes)" if dry else ("VERIFY" if args.verify else "APPLY")))
    print()

    for cap in man["capabilities"]:
        print("[%s]" % cap["id"])
        kind = cap.get("kind", "files")
        if args.apply and kind in ("new_file", "new_files", "patch"):
            if cap.get("patchId") == "skill-tool-tip-policy":
                for line in patch_policy(backend, dry):
                    print("  %s" % line)
                    if line.startswith(("SKIPPED", "MISSING")):
                        problems += 1
            else:
                for line in copy_new_files(backend, cap, dry):
                    print("  %s" % line)
                    if line.startswith(("MISSING", "WOULD")):
                        problems += 1
        for m in cap.get("markers", []):
            ok, detail = check_marker(backend, m)
            print("  %s  %s" % ("PASS" if ok else "FAIL", detail))
            if not ok:
                problems += 1
        if cap.get("status") == "not-yet-reapplied":
            print("  NOTE  not re-applied yet; source: %s" % cap.get("source", ""))
        print()

    ok_c, detail_c = compile_check(backend)
    print("%s  compile: %s" % ("PASS" if ok_c else "FAIL", detail_c))
    if not ok_c:
        problems += 1

    ok_s, detail_s = service_check()
    print("%s  computer-use: %s" % ("PASS" if ok_s else "FAIL", detail_s))
    if not ok_s:
        problems += 1

    print()
    if problems:
        print("RESULT  %d problem(s) -- customizations are NOT fully in place." % problems)
        return 1
    print("RESULT  every customization present and every marker matched.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
