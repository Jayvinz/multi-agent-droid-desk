#!/usr/bin/env python3
"""Rebuild WorkBuddy's skill-list cache from what is actually on disk.

The cache is a disk snapshot: the skill entries plus a signature over the
watched dirs/files. Writing it by hand without recomputing the signature makes
it stale the moment WorkBuddy reads it, so this recomputes what the host does.

Where skills actually live (as found on this machine, not as the old cache
assumed):
  userSettings  ~/.workbuddy/skills/<name>/SKILL.md
  builtin       ~/.workbuddy-ai/plugins/cache/workbuddy-builtin/
                <plugin>/<version>/SKILL.md

The builtin cache keeps SEVERAL versions per plugin. Scanning all of them
yields duplicate entries for the same skill, so only the newest version
directory is used.

Run with --dry-run first: it prints the diff and writes nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

HOME = Path(os.path.expanduser("~"))
CACHE = HOME / ".workbuddy" / ".skill-list-cache.json"
USER_SKILLS = HOME / ".workbuddy" / "skills"

# The builtin plugins unpacked here, not into the app install dir.
BUILTIN_ROOTS = [
    HOME / ".workbuddy-ai" / "plugins" / "cache" / "workbuddy-builtin",
    HOME / ".workbuddy" / "plugins" / "cache" / "workbuddy-builtin",
]

M = 0xFFFFFFFF


def strip_quotes(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def read_frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    if not m:
        return {}
    meta = {}
    key = None
    for line in m.group(1).split("\n"):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        if re.match(r"^[A-Za-z_][\w-]*\s*:", line) and not line[:1].isspace():
            key, _, val = line.partition(":")
            key = key.strip()
            meta[key] = strip_quotes(val)
        elif key and line[:1].isspace():
            meta[key] = (meta.get(key, "") + "\n" + line.strip()).strip()
    return meta


def win(path) -> str:
    return str(path).replace("/", "\\")


def version_key(name: str):
    """5.9.4-wb.42593613.gfa0a0901... -> comparable tuple of leading numbers."""
    nums = re.findall(r"\d+", name)
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def pick_latest_version(plugin_dir: Path):
    if not plugin_dir.is_dir():
        return None
    subs = [d for d in plugin_dir.iterdir() if d.is_dir() and (d / "SKILL.md").is_file()]
    if subs:
        return max(subs, key=lambda d: version_key(d.name))
    if (plugin_dir / "SKILL.md").is_file():
        return plugin_dir
    return None


def discover_user():
    out = []
    if not USER_SKILLS.is_dir():
        return out
    for d in sorted(USER_SKILLS.iterdir(), key=lambda p: p.name.lower()):
        if not d.is_dir() or not (d / "SKILL.md").is_file():
            continue
        fm = read_frontmatter(d / "SKILL.md")
        # The host shows display_name when a skill declares one, and the cache
        # stores that display form. slug = frontmatter name (the directory-ish
        # key); overrideKey always uses the slug.
        slug = fm.get("name") or d.name
        declared = fm.get("display_name")
        shown = declared or slug
        out.append({
            "name": shown,
            "declared_display_name": bool(declared),
            "slug": slug,
            "filePath": win(d / "SKILL.md"),
            "description": fm.get("description", ""),
            "source": "userSettings",
            "type": "prompt",
            "license": fm.get("license", "MIT"),
            "disable": False,
            "disableModelInvocation": False,
            "overrideKey": slug,
            "iconSource": d.name,
        })
    return out


def discover_builtin():
    out = []
    seen = set()
    for root in BUILTIN_ROOTS:
        if not root.is_dir():
            continue
        for plugin in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if not plugin.is_dir():
                continue
            ver = pick_latest_version(plugin)
            if ver is None:
                continue
            fm = read_frontmatter(ver / "SKILL.md")
            if not fm:
                continue
            slug = fm.get("name") or plugin.name
            if slug in seen:
                continue
            seen.add(slug)
            declared = fm.get("display_name")
            out.append({
                "name": declared or slug,
                "declared_display_name": bool(declared),
                "slug": slug,
                "filePath": win(ver / "SKILL.md"),
                "description": fm.get("description", ""),
                "source": "builtin",
                "type": "prompt",
                "disable": False,
                "disableModelInvocation": False,
                "overrideKey": slug,
                "iconSource": plugin.name,
            })
    return out


def compute_signature(dirs, files):
    ok = missing = s = x = 0
    for p in list(dirs) + list(files):
        try:
            st = os.stat(p)
        except OSError:
            missing += 1
            continue
        ok += 1
        v = st.st_mtime_ns & M
        s = (s + v) & M
        x ^= v
    return {"ok": ok, "missing": missing, "sum": s, "xor": x}


def build():
    old = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.is_file() else {}

    # Preserve user-set switches: a cache rebuild must not silently re-enable a
    # skill the user disabled, nor drop their override.
    #
    # Names used to be preserved too, on the theory that the host derives them
    # in ways we cannot reproduce. That theory cost us: a skill that gained a
    # `display_name` kept its stale Latin slug forever, because the old name was
    # preferred over the freshly parsed one. So the rule is now inverted — a
    # declared `display_name` always wins — and the old name is only kept when
    # the skill declares none, which is exactly when we would otherwise be
    # guessing.
    prev_by_key = {}
    prev_by_path = {}
    for r in old.get("results", []):
        if r.get("overrideKey"):
            prev_by_key[r["overrideKey"]] = r
        if r.get("filePath"):
            prev_by_path[r["filePath"]] = r

    # Note: skillOverrides ("user-invocable-only") lives in settings.json and is
    # applied by the host at load time, not baked into this cache. Verified: the
    # pre-existing cache recorded disableModelInvocation=false for skills that
    # settings.json lists as user-invocable-only. Do not merge the two here, or
    # the rebuilt cache would disagree with the original behaviour.

    results = discover_user() + discover_builtin()
    for e in results:
        p = prev_by_path.get(e["filePath"]) or prev_by_key.get(e.get("overrideKey"))
        if p:
            if p.get("name") and not e.get("declared_display_name"):
                e["name"] = p["name"]
            e["disable"] = p.get("disable", False)
            e["disableModelInvocation"] = p.get("disableModelInvocation", False)

    dirs = []
    files = []
    if USER_SKILLS.is_dir():
        dirs.append(win(USER_SKILLS))
        for d in sorted(USER_SKILLS.iterdir()):
            if d.is_dir():
                dirs.append(win(d))
    seen_dirs = set()
    for e in results:
        fp = Path(e["filePath"])
        files.append(win(fp))
        if fp.parent.name not in seen_dirs:
            dirs.append(win(fp.parent))
            seen_dirs.add(fp.parent.name)
        meta = fp.parent / "_skillhub_meta.json"
        if meta.is_file():
            files.append(win(meta))

    dirs = list(dict.fromkeys(dirs))
    files = list(dict.fromkeys(files))

    out = {
        "version": old.get("version", 6),
        "results": results,
        "watch": {"dirs": dirs, "files": files},
        "signature": compute_signature(dirs, files),
        "scopeKey": old.get("scopeKey") or [win(HOME / ".workbuddy")],
        "savedAt": int(time.time() * 1000),
    }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    old = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.is_file() else {}
    new = build()

    on = [r.get("name") for r in old.get("results", [])]
    nn = [r.get("name") for r in new["results"]]
    added = [n for n in nn if n not in on]
    removed = [n for n in on if n not in nn]

    print("old: %d entries, sig=%s" % (len(on), old.get("signature")))
    print("new: %d entries, sig=%s" % (len(nn), new["signature"]))
    print("  userSettings: %d   builtin: %d" % (
        sum(1 for r in new["results"] if r["source"] == "userSettings"),
        sum(1 for r in new["results"] if r["source"] == "builtin")))
    print()
    print("added   (%d): %s" % (len(added), ", ".join(added) or "-"))
    print("removed (%d): %s" % (len(removed), ", ".join(removed) or "-"))
    print()
    print("watch: %d dirs, %d files" % (len(new["watch"]["dirs"]), len(new["watch"]["files"])))
    stale = [p for p in new["watch"]["dirs"] + new["watch"]["files"] if not os.path.exists(p)]
    print("unresolvable: %d" % len(stale))
    for p in stale[:5]:
        print("   ", p)

    if args.dry_run:
        print("\ndry-run: nothing written")
        return 0

    # declared_display_name is bookkeeping for the merge above; the host has no
    # such field, so strip it before writing or the cache carries keys the
    # original never had.
    for r in new["results"]:
        r.pop("declared_display_name", None)

    CACHE.write_text(json.dumps(new, ensure_ascii=False, separators=(",", ":")),
                     encoding="utf-8")
    print("\nwrote %s" % CACHE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
