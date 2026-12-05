#!/usr/bin/env python3
"""Build a SkillHub-uploadable zip for multi-agent-droid-desk.

Validates the skill package, then writes a deterministic zip whose top level is
the skill directory. Intended to be the single build entry point locally and in
CI, so a green build means the artifact actually uploads.

Why this exists instead of calling skill-creator's package_skill.py:
  * that script has no exclusion rules, so it packs __pycache__/.git into the zip
  * it does not check the things SkillHub rejects at upload time
  * its zip is not byte-reproducible

Usage:
    python scripts/build_skillhub.py                 # validate + build into dist/
    python scripts/build_skillhub.py --tag v1.0.0    # also enforce tag == version
    python scripts/build_skillhub.py --check-only    # validate, no zip
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "multi-agent-droid-desk"
SKILL_NAME = "multi-agent-droid-desk"
DIST = REPO_ROOT / "dist"

# Mirrors the platform's upload filter (shouldSkipSkillPackEntry), so what we
# refuse to pack is exactly what the platform would have dropped anyway.
SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", ".git", "node_modules",
              "__MACOSX", "__pycache__"}
SKIP_SUFFIXES = (".egg-info", ".pyc", ".pyo")
SKIP_PREFIXES = ("._",)
SKIP_PATTERNS = re.compile(r"\.(swp|swx|tmp)$|~$")

# Platform limits that cause an upload to fail rather than degrade.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MIN_ICON_PX = 256
MAX_ICON_PX = 2048

EXIT_OK = 0
EXIT_INVALID = 1


class Problem(Exception):
    pass


def fail(msg):
    raise Problem(msg)


# --------------------------------------------------------------------------- #
# frontmatter
# --------------------------------------------------------------------------- #

def read_frontmatter(text):
    m = re.match(r"^---\s*\r?\n([\s\S]*?)\r?\n---\s*(?:\r?\n|$)", text)
    if not m:
        fail("SKILL.md has no YAML frontmatter")
    return m.group(1), text[m.end():]


def scalar(fm, key):
    """Read a top-level scalar the way the platform does: first matching line."""
    for line in fm.splitlines():
        m = re.match(r"^%s\s*:\s*(.*)$" % re.escape(key), line)
        if m:
            return m.group(1).strip().strip("'\"")
    return None


def check_skill_md():
    path = SKILL_DIR / "SKILL.md"
    if not path.is_file():
        fail("multi-agent-droid-desk/SKILL.md is missing")

    text = path.read_text(encoding="utf-8")
    fm, body = read_frontmatter(text)
    problems = []

    name = scalar(fm, "name")
    if not name:
        problems.append("frontmatter: missing 'name'")
    elif name != SKILL_NAME:
        problems.append("frontmatter: name %r != directory %r" % (name, SKILL_NAME))
    elif not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
        problems.append("frontmatter: name must be hyphen-case, got %r" % name)

    desc = scalar(fm, "description")
    if not desc:
        problems.append("frontmatter: missing 'description'")
        desc = ""
    else:
        # The platform reads this by line, so a folded block (description: >-)
        # would be stored as the literal string ">-". Reject it loudly.
        if desc in (">-", ">", "|", "|-"):
            problems.append(
                "frontmatter: description is a YAML block scalar; SkillHub reads one "
                "line and would store the literal %r — make it a single line" % desc)
        elif "<" in desc or ">" in desc:
            problems.append("frontmatter: description must not contain angle brackets")
        elif len(desc.split()) < 40:
            problems.append("frontmatter: description is only %d words; it drives "
                            "triggering, aim for 80-120" % len(desc.split()))
        elif ": " in desc:
            problems.append("frontmatter: description contains ': ', which breaks "
                            "strict YAML parsers")

    if scalar(fm, "agent_created") != "true":
        problems.append("frontmatter: missing 'agent_created: true' "
                        "(skill_manage cannot edit the skill without it)")

    version = scalar(fm, "version") or ""
    if not version:
        problems.append("frontmatter: missing 'version'")
    elif not re.fullmatch(r"\d+\.\d+\.\d+", version):
        problems.append("frontmatter: version %r is not semver MAJOR.MINOR.PATCH" % version)

    if len(body.split()) < 200:
        problems.append("SKILL.md body is only %d words; too thin to be useful"
                        % len(body.split()))

    # Display names decide what the marketplace shows. Missing them is not fatal
    # (the platform falls back to `name`), but a Chinese listing with a Latin
    # slug in the card is a bad first impression, so treat them as required.
    display = scalar(fm, "display_name")
    display_en = scalar(fm, "display_name_en")
    if not display:
        problems.append("frontmatter: missing 'display_name' (the card title users see)")
    if not display_en:
        problems.append("frontmatter: missing 'display_name_en'")
    for label, value in (("description_zh", scalar(fm, "description_zh")),
                         ("description_en", scalar(fm, "description_en"))):
        if not value:
            problems.append("frontmatter: missing %r" % label)
        elif "<" in value or ">" in value:
            problems.append("frontmatter: %s must not contain angle brackets" % label)
    if not scalar(fm, "author"):
        problems.append("frontmatter: missing 'author'")

    return {"name": name, "version": version, "description": desc, "body": body,
            "display_name": display or "", "display_name_en": display_en or ""}, problems


# --------------------------------------------------------------------------- #
# marketplace metadata
# --------------------------------------------------------------------------- #

def check_meta(version):
    path = SKILL_DIR / "_skillhub_meta.json"
    if not path.is_file():
        fail("multi-agent-droid-desk/_skillhub_meta.json is missing")
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        fail("_skillhub_meta.json is not valid JSON: %s" % e)
    if not isinstance(meta, dict):
        fail("_skillhub_meta.json must be an object")

    problems = []

    # The app deletes any installed dir whose meta claims source=marketplace but
    # lacks name/installedAt/version. A repo file must never make that claim.
    if meta.get("source") == "marketplace":
        problems.append(
            "_skillhub_meta.json declares source='marketplace'. The app removes such "
            "directories when installedAt/version are absent — this file is a source "
            "descriptor, not an install record. Remove the field.")

    if not str(meta.get("name") or "").strip():
        problems.append("_skillhub_meta.json: missing 'name'")
    if not str(meta.get("version") or "").strip():
        problems.append("_skillhub_meta.json: missing 'version'")
    elif meta["version"] != version:
        problems.append("_skillhub_meta.json version %r != SKILL.md version %r"
                        % (meta["version"], version))

    for key in ("description_zh", "description_en"):
        if not str(meta.get(key) or "").strip():
            problems.append("_skillhub_meta.json: missing '%s'" % key)

    for key in ("examples_zh", "examples_en"):
        val = meta.get(key)
        if not isinstance(val, list) or not val:
            problems.append("_skillhub_meta.json: '%s' must be a non-empty list" % key)
        elif not all(isinstance(x, str) and x.strip() for x in val):
            problems.append("_skillhub_meta.json: '%s' must contain non-empty strings" % key)

    icon_rel = str(meta.get("iconSource") or "").strip()
    if not icon_rel:
        problems.append("_skillhub_meta.json: missing 'iconSource'")
    elif re.match(r"^[a-z]+:", icon_rel):
        problems.append("_skillhub_meta.json: iconSource %r is a URL; use a path "
                        "inside the package so offline installs have an icon" % icon_rel)
    elif not (SKILL_DIR / icon_rel).is_file():
        problems.append("_skillhub_meta.json: iconSource %r does not exist" % icon_rel)

    return meta, problems


def png_size(path):
    """Return (w, h) from the IHDR chunk without any image library."""
    with open(path, "rb") as f:
        head = f.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    if head[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return w, h


def check_icon(icon_rel):
    path = SKILL_DIR / icon_rel
    if not path.is_file():
        return ["icon %r is missing" % icon_rel]
    if path.suffix.lower() != ".png":
        return ["icon must be PNG (SkillHub renders .png); got %r" % path.name]
    size = png_size(path)
    if not size:
        return ["icon %r is not a readable PNG" % icon_rel]
    w, h = size
    if w != h:
        return ["icon must be square, got %dx%d" % (w, h)]
    if w < MIN_ICON_PX:
        return ["icon is %dx%d; needs at least %d for a crisp listing" % (w, h, MIN_ICON_PX)]
    if w > MAX_ICON_PX:
        return ["icon is %dx%d; larger than %d wastes package size" % (w, h, MAX_ICON_PX)]
    return []


# --------------------------------------------------------------------------- #
# package contents
# --------------------------------------------------------------------------- #

def iter_package_files():
    """Every file that belongs in the upload, repo-noise excluded.

    Sorted by the POSIX relative path string, never by Path objects: PurePath
    comparison case-folds on Windows but not on POSIX, so sorting Paths gives a
    different order per platform and the zip stops being reproducible.
    """
    found = []
    for path in SKILL_DIR.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(SKILL_DIR)
        if any(part in SKIP_NAMES for part in rel.parts):
            continue
        if rel.name.startswith(SKIP_PREFIXES):
            continue
        if rel.name.endswith(SKIP_SUFFIXES):
            continue
        if SKIP_PATTERNS.search(rel.name):
            continue
        found.append(rel)
    found.sort(key=lambda p: p.as_posix())
    return found


def check_references(files, body):
    """Every bundled path mentioned in SKILL.md must actually ship."""
    problems = []
    shipped = {p.as_posix() for p in files}
    for m in re.finditer(r"`((?:scripts|references|assets)/[^`\s]+)`", body):
        ref = m.group(1)
        if ref not in shipped:
            problems.append("SKILL.md references %r but it is not in the package" % ref)
    for required in ("SKILL.md", "_skillhub_meta.json"):
        if required not in shipped:
            problems.append("%s is not in the package" % required)
    if "scripts/desk.py" not in shipped:
        problems.append("scripts/desk.py is not in the package")
    return problems


def check_python_syntax(files):
    problems = []
    for rel in files:
        if rel.suffix != ".py":
            continue
        src = (SKILL_DIR / rel).read_text(encoding="utf-8")
        try:
            compile(src, str(rel), "exec")
        except SyntaxError as e:
            problems.append("%s has a syntax error: %s (line %s)" % (rel, e.msg, e.lineno))
    return problems


# --------------------------------------------------------------------------- #
# zip
# --------------------------------------------------------------------------- #

def check_line_endings(files):
    """Text files must be LF in the working tree, not CRLF.

    `.gitattributes` declares `eol=lf`, but that only applies when Git writes
    the file. A rename or copy done outside Git leaves CRLF on disk, and the
    build then packs different bytes on Windows than on Linux. Catch it here
    instead of in a confusing cross-platform hash mismatch.
    """
    problems = []
    for rel in files:
        if rel.suffix in (".png", ".jpg", ".zip", ".ico"):
            continue
        data = (SKILL_DIR / rel).read_bytes()
        if b"\r\n" in data:
            problems.append("%s has CRLF line endings; the package must be LF "
                            "(run: git add --renormalize .)" % rel)
    return problems


def build_zip(files, out_path, version):
    """Deterministic zip: fixed timestamps, sorted order, deflate.

    Byte-identical across platforms. Two things zipfile leaves to the host and
    that therefore have to be pinned here:

    - central-directory entries are written in the order we hand them over, so
      the caller must pass a sort key that is stable across filesystems
    - ``create_system`` (the high byte of version-made-by) is 0 on Windows and
      3 on Unix; it is forced to 3 so a Linux CI run and a Windows dev box
      produce the same bytes
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".zip.tmp")

    # 1980-01-01 is the zip epoch; a fixed stamp makes rebuilds byte-identical.
    stamp = (1980, 1, 1, 0, 0, 0)

    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in files:
            src = SKILL_DIR / rel
            info = zipfile.ZipInfo("%s/%s" % (SKILL_NAME, rel.as_posix()), date_time=stamp)
            info.external_attr = (0o644 & 0xFFFF) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            # 0x03 << 8 | 20  ->  "made by Unix, spec 2.0"
            info.create_system = 3
            zf.writestr(info, src.read_bytes())

    os.replace(tmp, out_path)
    return out_path


def verify_zip(path, expected_files, version):
    """Re-read the artifact the way the platform does and report problems."""
    problems = []
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()

        # SkillHub locates the skill by this regex; anything else means 'not a skill'.
        if not any(re.search(r"(^|/)SKILL\.md$", n, re.I) for n in names):
            problems.append("zip has no SKILL.md at a discoverable depth")
        if not any(n.endswith("_skillhub_meta.json") for n in names):
            problems.append("zip has no _skillhub_meta.json")

        # A single top-level directory keeps extraction predictable.
        tops = {n.split("/", 1)[0] for n in names}
        if tops != {SKILL_NAME}:
            problems.append("zip must contain exactly one top-level dir %r, found %s"
                            % (SKILL_NAME, sorted(tops)))

        packed = {n.split("/", 1)[1] for n in names if "/" in n}
        missing = {p.as_posix() for p in expected_files} - packed
        if missing:
            problems.append("zip is missing %s" % sorted(missing))

        for n in names:
            if "\\" in n:
                problems.append("zip entry %r uses backslashes" % n)
            if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
                problems.append("zip entry %r is an absolute path" % n)
            if any(part in SKIP_NAMES for part in n.split("/")):
                problems.append("zip entry %r is build noise" % n)

        # Verify the frontmatter survived packing intact.
        skill_entry = next(n for n in names if re.search(r"(^|/)SKILL\.md$", n, re.I))
        fm, _ = read_frontmatter(zf.read(skill_entry).decode("utf-8"))
        if scalar(fm, "version") != version:
            problems.append("packed SKILL.md version %r != %r"
                            % (scalar(fm, "version"), version))

    size = path.stat().st_size
    if size > MAX_UPLOAD_BYTES:
        problems.append("zip is %.1f MB, over the platform's %d MB limit"
                        % (size / 1024 / 1024, MAX_UPLOAD_BYTES // 1024 // 1024))
    return problems


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description="Build a SkillHub-uploadable zip.")
    ap.add_argument("--tag", help="git tag to enforce, e.g. v1.0.0")
    ap.add_argument("--check-only", action="store_true", help="validate without writing a zip")
    ap.add_argument("--out-dir", default=str(DIST), help="output directory (default: dist/)")
    args = ap.parse_args()

    if not SKILL_DIR.is_dir():
        print("error: %s not found" % SKILL_DIR, file=sys.stderr)
        return EXIT_INVALID

    print("validating %s/ ..." % SKILL_NAME)
    try:
        info, problems = check_skill_md()
        meta, meta_problems = check_meta(info["version"])
        icon_problems = check_icon(str(meta.get("iconSource") or ""))

        files = iter_package_files()
        problems = problems + meta_problems + icon_problems
        problems += check_references(files, info["body"])
        problems += check_python_syntax(files)
        problems += check_line_endings(files)

        if args.tag:
            tag = args.tag.strip()
            expected = tag[1:] if tag[:1] in ("v", "V") else tag
            if expected != info["version"]:
                problems.append("tag %r does not match version %r in SKILL.md"
                                % (tag, info["version"]))
    except Problem as e:
        print("FAIL  %s" % e, file=sys.stderr)
        return EXIT_INVALID

    if problems:
        print("FAIL  %d problem(s):" % len(problems), file=sys.stderr)
        for p in problems:
            print("  - %s" % p, file=sys.stderr)
        return EXIT_INVALID

    print("  ok  frontmatter   name=%s version=%s desc=%d words"
          % (info["name"], info["version"], len(info["description"].split())))
    print("  ok  metadata      %d zh + %d en examples"
          % (len(meta["examples_zh"]), len(meta["examples_en"])))
    print("  ok  icon          %dx%d %s"
          % (png_size(SKILL_DIR / meta["iconSource"]) + (meta["iconSource"],)))
    print("  ok  contents      %d files, python syntax clean" % len(files))

    if args.check_only:
        print("check-only: no zip written")
        return EXIT_OK

    out = Path(args.out_dir).resolve() / ("%s.zip" % SKILL_NAME)
    build_zip(files, out, info["version"])

    problems = verify_zip(out, files, info["version"])
    if problems:
        print("FAIL  artifact verification:", file=sys.stderr)
        for p in problems:
            print("  - %s" % p, file=sys.stderr)
        return EXIT_INVALID

    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    print()
    print("built %s" % out)
    print("  size    %.1f KB" % (out.stat().st_size / 1024))
    print("  sha256  %s" % digest)
    print("  entries %d" % len(files))

    # Hand these to the release step rather than re-deriving them there.
    github_env = os.environ.get("GITHUB_ENV")
    if github_env:
        with open(github_env, "a", encoding="utf-8") as f:
            f.write("SKILL_ZIP=%s\n" % out)
            f.write("SKILL_ZIP_SHA256=%s\n" % digest)
            f.write("SKILL_VERSION=%s\n" % info["version"])
        print("  wrote SKILL_ZIP / SKILL_ZIP_SHA256 / SKILL_VERSION to GITHUB_ENV")

    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
