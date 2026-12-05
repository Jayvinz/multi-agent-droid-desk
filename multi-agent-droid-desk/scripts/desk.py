#!/usr/bin/env python3
"""multi-agent-droid-desk - multi-agent arbitration for shared Android devices.

WHY ON THE DEVICE
    The registry lives at /data/local/tmp/.multi-agent-droid-desk so it is shared by
    every agent on every host that can reach the device over adb. Mutual
    exclusion uses `mkdir`, which is an atomic create-if-not-exists on Android:
    exactly one caller creates the directory, so exactly one wins. No daemon, no
    database, no host-side coordination needed.

TWO CONTENTION CLASSES
    exclusive   exactly one holder; blocks every other mode.
                modes: interactive (80), analysis (60), exclusive (60)
    concurrent  many holders, one file each under readers/; blocks exclusive,
                does not block each other.
                modes: background (30), shared (20)

    A concurrent holder never starts while an exclusive holder is active, and an
    exclusive request waits for concurrent holders to drain. That is what stops
    an install/pull from corrupting a UI walkthrough, without serialising every
    background job behind every other one.

CRASH SAFETY
    Every lease declares the maximum time it expects to need (--eta) and
    heartbeats. A holder whose heartbeat is older than its TTL, or which passed
    its hard deadline, is reclaimed automatically - so agents can die mid-task
    without wedging the device forever.

Zero third-party dependencies. Python 3.8+ and adb.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime

# --------------------------------------------------------------- constants

# Registry lives on the device, outside every app sandbox, so it survives
# `adb install`, app reinstall and even a script redeploy. Both paths carry the
# full skill name; there is no shorter alias and no legacy fallback, because
# nothing has ever shipped to anyone else.
REG_ROOT = "/data/local/tmp/.multi-agent-droid-desk"


def default_state_dir():
    """Host-side index directory, following the OS convention rather than a
    product's own config tree.

    This deliberately does NOT live under one agent's private directory. The
    whole point of the skill is that several agents - possibly from different
    vendors - share the same devices, so an index only one of them can find is
    an index the others will contradict. Pools and affinity are therefore
    ordinary per-user application state.

    Override with MULTI_AGENT_DROID_DESK_STATE when a shared location is wanted
    (a CI cache, a synced folder, or a second host pointing at the same index).
    """
    override = (os.environ.get("MULTI_AGENT_DROID_DESK_STATE") or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"), "AppData", "Local")
    else:
        base = os.environ.get("XDG_STATE_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "multi-agent-droid-desk")


LOCAL_STATE = default_state_dir()

#                  mode          class      default priority
MODES = {
    "interactive": ("exclusive", 80),   # human steering the UI right now
    "exclusive":   ("exclusive", 60),   # generic "needs the whole device"
    "analysis":    ("exclusive", 60),   # reverse engineering / tracing
    "background":  ("concurrent", 30),  # install, pull, logcat scrape, build push
    "shared":      ("concurrent", 20),  # read-only observation
}

# Maintenance kinds destroy every agent's session, not just the screen.
MAINTENANCE_KINDS = {
    "reboot":    "reboot / restart the device",
    "shutdown":  "power the device off",
    "recovery":  "reboot into recovery",
    "bootloader": "reboot into the bootloader",
    "remount":   "remount /system read-write, change system state",
    "wipe":      "wipe data / factory reset",
    "custom":    "any other operation that invalidates every open session",
}

DEFAULT_TTL = 150
# Slack past a holder's declared --eta. This is NOT an execution deadline: a
# holder that keeps heartbeating owns the device for as long as it needs, and
# --eta is advisory (queue estimates, preemption decisions, and the trigger for
# asking a tool "are you still alive?"). Forcing a cooperative agent out at
# eta+grace punishes honesty about estimates. What actually revokes a lease is a
# dead heartbeat, which is unambiguous evidence the agent is gone.
ETA_GRACE = 30
DEFAULT_WAIT = 1800
GATE_WAIT = 12
EXIT_BUSY = 4          # someone holds it / wait timed out
EXIT_STALE = 5         # your lease is gone (reclaimed, stolen, or expired)
EXIT_MAINTENANCE = 6   # device closed for a reboot/shutdown
EXIT_OFFLINE = 7       # device not reachable right now - wait and retry

EXIT_MEANING = {
    0: "ok",
    4: "busy or wait timeout",
    5: "lease lost - stop touching the device",
    6: "maintenance barrier in place",
    7: "device offline - it may come back; retry or wait-online",
}


# --------------------------------------------------------------- utilities

def die(msg, code=1):
    print("error: " + str(msg), file=sys.stderr)
    sys.exit(code)


def warn(msg):
    print("warn: " + str(msg), file=sys.stderr)


def rid(n=6):
    return "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(n))


def b64(s):
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def shell_quote(s):
    return "'" + str(s).replace("'", "'\\''") + "'"


def safe_name(s):
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(s))


def fmt_age(sec):
    sec = int(max(0, sec))
    if sec < 60:
        return "%ds" % sec
    if sec < 3600:
        return "%dm%02ds" % (sec // 60, sec % 60)
    return "%dh%02dm" % (sec // 3600, (sec % 3600) // 60)


def fmt_dur(sec):
    sec = int(max(0, sec))
    if sec < 60:
        return "%ds" % sec
    if sec < 3600:
        return "%dm" % round(sec / 60.0)
    return "%dh%dm" % (sec // 3600, (sec % 3600) // 60)


def agent_full_id():
    """Stable per-agent identity, used for pool affinity.

    Priority:
      1. LEASE_AGENT / AGENT_NAME / ... - explicit, authoritative
      2. a host session id (CODEBUDDY_SESSION_ID, CLAUDE_SESSION_ID, ...) -
         stable across every command one agent runs, and unique per session.
         This is what makes "the same agent" real: cwd alone is a *position*,
         not an identity, so two agents in one repo would collide.
      3. cwd + user - last resort outside a host that exposes a session id
    """
    explicit = (
        os.environ.get("LEASE_AGENT")
        or os.environ.get("AGENT_NAME")
        or os.environ.get("CLAUDE_AGENT_NAME")
        or os.environ.get("WORKBUDDY_AGENT_NAME")
    )
    if explicit:
        return explicit
    for var in ("CODEBUDDY_SESSION_ID", "CLAUDE_SESSION_ID", "WORKBUDDY_SESSION_ID"):
        sid = (os.environ.get(var) or "").strip()
        if sid:
            return sid
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "agent"
    cwd = os.path.abspath(os.getcwd()).replace("\\", "/")
    return "cwd:%s:%s" % (user.lower()[:10], cwd)


def agent_name():
    """Short, stable agent id. Long ids are pure token noise in every listing."""
    full = agent_full_id()
    if full.startswith("cwd:"):
        # already human-scale: user + directory name
        parts = full.split(":")
        tail = os.path.basename(parts[-1].rstrip("/\\")) or "root"
        return "%s-%s" % (parts[1], tail)[:28]
    # a raw UUID would swamp every `list` row, so show a stable short slice
    if len(full) >= 8 and "-" in full and full.count("-") >= 4:
        return "sess-" + full.split("-")[0]
    return full[:28]


def host_name():
    try:
        import socket
        return socket.gethostname().split(".")[0]
    except Exception:
        return "host"


def lease_class(mode):
    return MODES[mode][0]


# --------------------------------------------------------------- adb layer

_ADB = None


def find_adb():
    global _ADB
    if _ADB:
        return _ADB
    explicit = os.environ.get("ANDROID_ADB")
    if explicit and os.path.isfile(explicit):
        _ADB = explicit
        return _ADB
    cands = []
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        base = os.environ.get(var)
        if base:
            cands += [os.path.join(base, "platform-tools", "adb"),
                      os.path.join(base, "platform-tools", "adb.exe")]
    cands += [
        os.path.expanduser("~/AppData/Local/Android/Sdk/platform-tools/adb.exe"),
        os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
        os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
        "C:/Android/Sdk/platform-tools/adb.exe",
        "D:/Android/Sdk/platform-tools/adb.exe",
        "/usr/local/bin/adb",
        "/opt/homebrew/bin/adb",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            _ADB = c
            return _ADB
    w = shutil.which("adb")
    if w:
        _ADB = w
        return _ADB
    die("adb not found. Set ANDROID_ADB (full path to adb) or ANDROID_HOME.")
    return ""


def adb(args, timeout=25, stdin_text=None):
    cmd = [find_adb()] + list(args)
    try:
        p = subprocess.run(cmd, input=stdin_text, capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return 124, "", "adb timed out after %ss" % timeout
    except FileNotFoundError:
        die("adb not executable: " + cmd[0])
        return 127, "", ""
    return p.returncode, p.stdout or "", p.stderr or ""


def sh(serial, script, timeout=25):
    return adb(["-s", serial, "shell", script], timeout=timeout)


def dev_now(serial):
    rc, out, _ = sh(serial, "date +%s", timeout=12)
    out = (out or "").strip()
    if not out.isdigit():
        # The device vanished mid-operation. This is not "your lease is gone" -
        # the lease may still be intact on the device. Say offline so the caller
        # knows to wait for a replug instead of abandoning the lease.
        die("%s is not answering (unplugged or rebooting?). Reconnect and retry."
            % serial, EXIT_OFFLINE)
    return int(out)


def dev_write(serial, path, content):
    """Atomic-ish write: unique temp file, then mv into place."""
    tmp = path + ".tmp." + rid(8)
    script = (
        "printf %%s %s | base64 -d > %s && mv -f %s %s && echo __OK__"
        % (shell_quote(b64(content)), shell_quote(tmp), shell_quote(tmp), shell_quote(path))
    )
    rc, out, err = sh(serial, script, timeout=20)
    if "__OK__" not in out:
        die("device write failed (%s): %s" % (path, (err or out).strip()))


def dev_read(serial, path):
    rc, out, _ = sh(serial, "cat %s 2>/dev/null" % shell_quote(path), timeout=15)
    return out if (rc == 0 and out and out.strip()) else None


def dev_mkdirp(serial, *dirs):
    script = "mkdir -p %s 2>/dev/null; echo __OK__" % " ".join(shell_quote(d) for d in dirs)
    rc, out, _ = sh(serial, script, timeout=20)
    return "__OK__" in out


def dev_rm(serial, path):
    sh(serial, "rm -f %s 2>/dev/null; echo __OK__" % shell_quote(path), timeout=15)


def dev_rmdir(serial, path):
    sh(serial, "rmdir %s 2>/dev/null" % shell_quote(path), timeout=15)


def dev_mv(serial, src, dst):
    sh(serial, "mv %s %s 2>/dev/null; echo __OK__" % (shell_quote(src), shell_quote(dst)), timeout=15)


def dev_ls(serial, path):
    rc, out, _ = sh(serial, "ls -1 %s 2>/dev/null" % shell_quote(path), timeout=15)
    return [n.strip() for n in (out or "").splitlines() if n.strip()]


# --------------------------------------------------------------- devices

def list_devices():
    rc, out, err = adb(["devices", "-l"], timeout=15)
    if rc != 0:
        die("adb devices failed: " + (err or out).strip())
    devs = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        d = {"serial": parts[0], "state": parts[1], "model": "", "product": "", "device": "",
             "transport": ""}
        for kv in parts[2:]:
            if ":" in kv:
                k, v = kv.split(":", 1)
                if k in d:
                    d[k] = v
        devs.append(d)
    return devs


def online_devices():
    return [d for d in list_devices() if d["state"] == "device"]


def resolve_device(hint, wait=0.0, quiet=False):
    """Map a user-supplied hint to exactly one device, or exit EXIT_OFFLINE.

    Order: exact serial -> ':'/'_' normalised serial -> serial prefix ->
    model/product -> case-insensitive substring. Ambiguity is an error that
    lists candidates; we never silently pick a device for the user.

    A named hint that matches nothing online is reported as EXIT_OFFLINE, not a
    generic error: unplugged is different from wrong, and the caller should know
    whether to wait for a replug or to fix the name. With quiet=True the same
    failure exits without printing, for callers that poll.
    """
    def _fail(msg, code=EXIT_OFFLINE):
        if quiet:
            raise SystemExit(code)
        die(msg, code)
    deadline = None if not wait else time.time() + wait
    while True:
        devs = online_devices()
        if devs:
            break
        if deadline is not None and time.time() >= deadline:
            _fail("no online Android device after waiting %ss. Reconnect it, then retry."
                % int(wait), EXIT_OFFLINE)
        if deadline is None:
            _fail("no online Android device (adb devices shows none). "
                "Connect a device / start the emulator first, or use --online-wait.",
                EXIT_OFFLINE)
        time.sleep(2)

    if hint is None or str(hint).strip() == "":
        env = (os.environ.get("ANDROID_SERIAL") or "").strip()
        if env:
            hint = env
        elif len(devs) == 1:
            return devs[0]
        else:
            _fail("several devices online; pick one with --device:\n" + _dev_table(devs))

    h = str(hint).strip()
    norm = h.replace("_", ":")
    for d in devs:
        if d["serial"] == h:
            return d
    for d in devs:
        if d["serial"].replace("_", ":") == norm:
            return d
    pre = [d for d in devs if d["serial"].startswith(h)]
    if len(pre) == 1:
        return pre[0]
    if len(pre) > 1:
        _fail("'%s' is ambiguous: %s" % (h, ", ".join(x["serial"] for x in pre)))
    for field in ("model", "product", "device"):
        m = [d for d in devs if d[field].lower() == h.lower()]
        if len(m) == 1:
            return m[0]
        if len(m) > 1:
            _fail("'%s' matches %d devices: %s"
                % (h, len(m), ", ".join(x["serial"] for x in m)))
    low = h.lower()
    sub = [d for d in devs if low in d["serial"].lower() or low in d["model"].lower()]
    if len(sub) == 1:
        return sub[0]
    if len(sub) > 1:
        _fail("'%s' matches several devices: %s"
            % (h, ", ".join(x["serial"] for x in sub)))
    # Named device is not here. If it is known but disconnected, say so: it may
    # just be unplugged, and waiting is the right move rather than retyping.
    offline = [d for d in list_devices() if d["state"] != "device"
               and (d["serial"] == h or h.lower() in d["serial"].lower())]
    if offline:
        _fail("%s is present but not usable (state: %s). Wait for it, or use --online-wait."
            % (offline[0]["serial"], offline[0]["state"]), EXIT_OFFLINE)
    _fail("no device matches '%s'. Online:\n%s" % (h, _dev_table(devs)), EXIT_OFFLINE)
    return None


def pick_device(args):
    """resolve_device + the command's --online-wait, so every subcommand gets
    the same replug tolerance without repeating the plumbing."""
    return resolve_device(getattr(args, "device", None),
                          wait=float(getattr(args, "online_wait", 0.0) or 0.0))


def _could_be_offline(hint):
    """Would this hint plausibly match a device that is currently unplugged?

    A serial-looking hint (contains ':' or digits, or looks like an emulator
    name) may simply be detached, so waiting is reasonable. A hint that matches
    an attached device's *other* attributes but not this one is a naming error
    only if it looks nothing like a serial. Conservative by design: when unsure,
    say it could be offline, because waiting is the recoverable choice.
    """
    h = str(hint or "").strip()
    if not h:
        return True
    return bool(re.search(r"[:.\d]", h)) or "emulator" in h.lower()


def _dev_table(devs):
    lines = []
    for d in devs:
        tag = "" if d["state"] == "device" else "  [%s]" % d["state"]
        lines.append("  %-24s %s%s" % (d["serial"], d["model"] or "?", tag))
    return "\n".join(lines)


# --------------------------------------------------------------- registry layout

def paths(serial):
    base = "%s/dev/%s" % (REG_ROOT, safe_name(serial))
    return {
        "base": base,
        "owner": base + "/owner",            # exclusive holder
        "readers": base + "/readers",        # concurrent holders, one file each
        "queue": base + "/queue",            # waiters
        "graveyard": base + "/graveyard",    # reclaimed leases, for forensics
        "events": base + "/events.jsonl",
        "preempt": base + "/preempt",        # high-priority intent marker
        "maint": base + "/maintenance",      # maintenance intent / closed door
        "boot": base + "/boot_id",           # boot generation, survives reboot
        "gate": "%s/gates/%s.lock" % (REG_ROOT, safe_name(serial)),
    }


def read_boot_id(serial):
    rc, out, _ = sh(serial, "cat /proc/sys/kernel/random/boot_id 2>/dev/null", timeout=12)
    val = (out or "").strip()
    return val if val else None


def age_of(rec, dev_sec, field="started_at"):
    """Seconds since a device-clock timestamp. Always compare like with like."""
    try:
        return max(0, int(dev_sec) - int(rec.get(field, dev_sec)))
    except (TypeError, ValueError):
        return 0


def ensure_registry(serial):
    p = paths(serial)
    ok = dev_mkdirp(serial, p["base"], p["readers"], p["queue"], p["graveyard"],
                    REG_ROOT + "/gates")
    if not ok:
        die("cannot create the registry on %s.\n"
            "/data/local/tmp must be writable (normal on stock, userdebug and emulators).\n"
            "Run: desk.py doctor" % serial)


def _json_lines(raw):
    out = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        if isinstance(o, dict):
            out.append(o)
    return out


def read_owner(serial):
    recs = _json_lines(dev_read(serial, paths(serial)["owner"]))
    return recs[-1] if recs else None


def read_readers(serial):
    p = paths(serial)
    names = [n for n in dev_ls(serial, p["readers"]) if n.endswith(".json")]
    if not names:
        return []
    script = "; ".join(
        "echo '@@'%s; cat %s 2>/dev/null"
        % (shell_quote(n), shell_quote(p["readers"] + "/" + n))
        for n in names
    )
    rc, out, _ = sh(serial, script, timeout=25)
    out = out or ""
    groups, cur = [], None
    for line in out.splitlines():
        if line.startswith("@@"):
            cur = {"_file": line[2:].strip()}
            groups.append(cur)
        elif cur is not None and line.strip():
            j = _json_lines(line)
            if j:
                cur.update(j[0])
    return groups


def all_holders(serial):
    """[(record, kind)] kind in {'owner','reader'}"""
    out = []
    o = read_owner(serial)
    if o:
        out.append((o, "owner"))
    for r in read_readers(serial):
        out.append((r, "reader"))
    return out


def expired(rec, dev_sec):
    """Is this record provably abandoned?

    Only two things qualify, and both mean "the owner is gone":
      * the heartbeat is older than the TTL  -> process died or stopped talking
      * the holder is a *maintenance* barrier past its hard deadline (that one
        is a barrier, not a worker, so a stale barrier must not block forever)

    A normal lease that is merely past its declared ETA is NOT abandoned: it may
    be a cooperative agent that underestimated. Overrunning is surfaced through
    `overdue()` so peers can preempt deliberately, not by silently revoking.
    """
    hb = int(rec.get("heartbeat_at", 0) or 0)
    ttl = int(rec.get("ttl", DEFAULT_TTL) or DEFAULT_TTL)
    age = dev_sec - hb
    if age > ttl:
        return "heartbeat %s old > ttl %ss" % (fmt_age(age), ttl)
    if rec.get("kind") and rec.get("state"):       # maintenance barrier
        dl = rec.get("hard_deadline")
        if dl and dev_sec > int(dl):
            return "maintenance passed its deadline by %s" % fmt_dur(dev_sec - int(dl))
    return None


def overdue(rec, dev_sec):
    """Seconds past the declared ETA, or 0. Advisory, not a revocation trigger."""
    try:
        return max(0, int(dev_sec) - int(rec.get("hard_deadline", dev_sec)))
    except (TypeError, ValueError):
        return 0


def log_event(serial, kind, payload):
    rec = dict(payload)
    rec["event"] = kind
    rec["at"] = int(time.time())
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    sh(serial, 'printf %%s %s | base64 -d >> %s 2>/dev/null; echo __OK__'
       % (shell_quote(b64(line)), shell_quote(paths(serial)["events"])), timeout=15)


def mirror(serial, rec):
    try:
        os.makedirs(LOCAL_STATE, exist_ok=True)
        path = os.path.join(LOCAL_STATE, "last_%s.json" % safe_name(serial))
        if rec is None:
            if os.path.exists(path):
                os.remove(path)
            return
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# --------------------------------------------------------------- the gate

def enter_gate(serial, wait=GATE_WAIT):
    gate = paths(serial)["gate"]
    script = "mkdir %s 2>/dev/null && echo __HELD__" % shell_quote(gate)
    end = time.time() + wait
    delay = 0.05
    while True:
        rc, out, _ = sh(serial, script, timeout=15)
        if "__HELD__" in out:
            return True
        if time.time() >= end:
            return False
        time.sleep(delay + random.uniform(0, 0.05))
        delay = min(delay * 1.6, 0.8)


def exit_gate(serial):
    dev_rmdir(serial, paths(serial)["gate"])


def break_stale_gate(serial, dev_sec):
    gate = paths(serial)["gate"]
    rc, out, _ = sh(serial, "stat -c %%Y %s 2>/dev/null" % shell_quote(gate), timeout=10)
    ts = (out or "").strip()
    if ts.isdigit() and dev_sec - int(ts) > GATE_WAIT + 30:
        warn("clearing a stale gate left by a dead agent (%ss old)" % (dev_sec - int(ts)))
        dev_rmdir(serial, gate)


# --------------------------------------------------------------- pools
#
# A pool is "any of these devices will do". It lives on the host, not on a
# device, because it describes a *choice between* devices and no single device
# can be authoritative about that. Single-host by design: two hosts would keep
# two indexes and could pick differently, though the per-device mkdir lock still
# prevents two agents from ever holding the same device at once.
#
# Pools are scoped per project (by cwd) so a UI-test pool defined in one repo
# cannot be silently borrowed by another repo.

POOLS_FILE = os.path.join(LOCAL_STATE, "pools.json")
POOLS_LOCK = POOLS_FILE + ".lock"


class PoolBusy(Exception):
    pass


@contextlib.contextmanager
def pools_locked(timeout=10.0):
    """Cross-process mutual exclusion for the index file.

    O_CREAT|O_EXCL is atomic on both POSIX and Windows, which is the same
    primitive the on-device registry uses for leases.
    """
    os.makedirs(os.path.dirname(POOLS_FILE), exist_ok=True)
    deadline = time.time() + timeout
    fd = None
    while True:
        try:
            fd = os.open(POOLS_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            # a crash can strand the lock; only reclaim a genuinely stale one
            try:
                age = time.time() - os.path.getmtime(POOLS_LOCK)
            except OSError:
                age = 0
            if age > 30:
                try:
                    os.unlink(POOLS_LOCK)
                except OSError:
                    pass
                continue
            if time.time() >= deadline:
                raise PoolBusy("pool index is locked (%s); retry shortly" % POOLS_LOCK)
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            os.close(fd)
        finally:
            try:
                os.unlink(POOLS_LOCK)
            except OSError:
                pass


def project_key():
    """Scope pools to the project the agent is working in.

    Normalised to forward slashes and case-folded on Windows: the same directory
    reaches this function as `C:\\a\\b`, `C:/a/b` or `c:/A/B` depending on how the
    caller was started, and a pool defined under one spelling must be found under
    the others. Without this, `pool list` reported "no pools" right after
    `pool add` succeeded.
    """
    key = os.path.abspath(os.getcwd()).replace("\\", "/")
    if os.name == "nt":
        key = key.lower()
    return key.rstrip("/") or "/"


def read_pools():
    try:
        raw = open(POOLS_FILE, encoding="utf-8").read()
    except FileNotFoundError:
        return {}
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        warn("%s is not valid JSON; treating the pool index as empty" % POOLS_FILE)
        return {}
    return data if isinstance(data, dict) else {}


def migrate_pool_keys(data):
    """Fold legacy backslash/case variants of a project key onto the new form.

    Pre-1.2 indexes were keyed by the raw abspath, so the same project could
    appear as `C:\\\\a\\\\b` and `c:/a/b`. Merging is safe here because the
    variant strings all denote the same directory.
    """
    out, changed = {}, False
    for key, val in data.items():
        if key.startswith("_"):
            out[key] = val
            continue
        norm = key.replace("\\", "/")
        if os.name == "nt":
            norm = norm.lower()
        norm = norm.rstrip("/") or "/"
        if norm != key:
            changed = True
        if norm in out and isinstance(out[norm], dict) and isinstance(val, dict):
            merged = dict(val)
            merged.update(out[norm])          # the new-form entry wins
            out[norm] = merged
        else:
            out[norm] = val
    return out, changed


def write_pools(data):
    """Atomic: a reader never sees a half-written index."""
    os.makedirs(os.path.dirname(POOLS_FILE), exist_ok=True)
    tmp = POOLS_FILE + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, POOLS_FILE)


def pools_for_project(data=None):
    data = read_pools() if data is None else data
    data, changed = migrate_pool_keys(data)
    if changed:
        try:
            write_pools(data)
        except OSError:
            pass
    entry = data.get(project_key(), {})
    return entry if isinstance(entry, dict) else {}


def pool_define(name, matches, sticky_default=False):
    with pools_locked():
        data = read_pools()
        proj = data.setdefault(project_key(), {})
        proj[name] = {
            "match": list(matches),
            "sticky_default": bool(sticky_default),
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        write_pools(data)
    return proj[name]


def pool_remove(name):
    with pools_locked():
        data = read_pools()
        proj = data.get(project_key(), {})
        if name not in proj:
            return False
        del proj[name]
        write_pools(data)
    return True


def pool_get(name):
    pool = pools_for_project().get(name)
    if not pool:
        raise Problem("no pool named %r in this project.\n"
                      "Define one first:  desk.py pool add %s --match <serial-or-model>\n"
                      "Existing pools:    %s"
                      % (name, name, ", ".join(sorted(pools_for_project())) or "(none)"))
    return pool


def pool_devices(pool):
    """Online devices a pool covers, in declaration order.

    Each entry in `match` follows resolve_device's rules (exact serial, serial
    prefix, model, substring), but a match must be unambiguous within the pool:
    silently expanding a sloppy pattern would hand out a device the caller never
    meant to include.
    """
    devs = online_devices()
    out, problems = [], []
    for hint in pool.get("match", []):
        hits = [d for d in devs if device_matches(d, hint)]
        if not hits:
            problems.append("no online device matches %r" % hint)
            continue
        if len(hits) > 1:
            problems.append("%r matches %d devices (%s); make it specific"
                            % (hint, len(hits), ", ".join(h["serial"] for h in hits)))
            continue
        if hits[0] not in out:
            out.append(hits[0])
    return out, problems


def device_matches(d, hint):
    """Same precedence as resolve_device, applied to one candidate."""
    h = str(hint).strip()
    if not h:
        return False
    if d["serial"] == h or d["serial"].replace("_", ":") == h.replace("_", ":"):
        return True
    if d["serial"].startswith(h):
        return True
    for field in ("model", "product", "device"):
        if (d.get(field) or "").lower() == h.lower():
            return True
    low = h.lower()
    return low in d["serial"].lower() or low in (d["model"] or "").lower()


def pool_affinity(agent, pool_name):
    """Last device this agent used from this pool, if still defined."""
    proj = pools_for_project()
    aff = proj.get("_affinity", {})
    rec = aff.get(agent, {}).get(pool_name)
    return rec if isinstance(rec, dict) else None


def pool_remember(agent, pool_name, serial):
    with pools_locked():
        data = read_pools()
        proj = data.setdefault(project_key(), {})
        aff = proj.setdefault("_affinity", {})
        aff.setdefault(agent, {})[pool_name] = {
            "serial": serial,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        write_pools(data)


def pool_last_used(pool_name, serial):
    """Timestamp string for sorting; empty when never used through this pool."""
    proj = pools_for_project()
    for agent, pools in (proj.get("_affinity", {}) or {}).items():
        rec = (pools or {}).get(pool_name) or {}
        if rec.get("serial") == serial:
            return rec.get("at") or ""
    return ""


def device_held(serial):
    """True when an unexpired exclusive lease is live on this device."""
    ensure_registry(serial)
    dev_sec = dev_now(serial)
    for rec, kind in all_holders(serial):
        if expired(rec, dev_sec):
            continue
        if kind == "owner" or (rec.get("class") == "exclusive"):
            return True
    return False


# --------------------------------------------------------------- queue

def queue_entries(serial):
    p = paths(serial)
    names = [n for n in dev_ls(serial, p["queue"]) if n.endswith(".json")]
    if not names:
        return []
    script = "; ".join(
        "echo '@@'%s; cat %s 2>/dev/null" % (shell_quote(n), shell_quote(p["queue"] + "/" + n))
        for n in names
    )
    rc, out, _ = sh(serial, script, timeout=25)
    out = out or ""
    entries, cur = [], None
    for line in out.splitlines():
        if line.startswith("@@"):
            cur = {"_file": line[2:].strip()}
            entries.append(cur)
        elif cur is not None and line.strip():
            j = _json_lines(line)
            if j:
                cur.update(j[0])
    for e in entries:
        e.setdefault("priority", 0)
        e.setdefault("eta_sec", 0)
    entries.sort(key=lambda e: (-int(e.get("priority", 0)), str(e.get("_file", ""))))
    return entries


def queue_add(serial, rec):
    prio = max(0, min(int(rec.get("priority", 0)), 998))
    name = "%03d_%s_%s.json" % (999 - prio, "%013d" % int(time.time() * 1000), rid(4))
    dev_write(serial, paths(serial)["queue"] + "/" + name,
              json.dumps(rec, ensure_ascii=False) + "\n")
    return name


def queue_drop(serial, name):
    dev_rm(serial, paths(serial)["queue"] + "/" + name)


# --------------------------------------------------------------- lease ops

class Lease(object):
    def __init__(self, serial, mode, task, eta, priority=None, agent=None,
                 ttl=DEFAULT_TTL, note=""):
        self.serial = serial
        self.mode = mode
        self.cls = lease_class(mode)
        self.task = task
        self.eta = int(eta)
        self.priority = int(priority) if priority is not None else MODES[mode][1]
        self.agent = agent or agent_name()
        self.ttl = int(ttl)
        self.note = note or ""
        self.lease_id = "%s-%s" % (time.strftime("%H%M%S"), rid(5))

    def record(self, dev_sec):
        # the hard deadline is the contract: when it passes, anyone may reclaim
        return {
            "lease_id": self.lease_id,
            "serial": self.serial,
            "agent": self.agent,
            "host": host_name(),
            "pid": os.getpid(),
            "mode": self.mode,
            "class": self.cls,
            "exclusive": self.cls == "exclusive",
            "task": self.task,
            "priority": self.priority,
            "eta_sec": self.eta,
            "started_at": dev_sec,
            "heartbeat_at": dev_sec,
            "ttl": self.ttl,
            "hard_deadline": dev_sec + self.eta + ETA_GRACE,
            "note": self.note,
            "cwd": os.getcwd(),
        }


def conflict(serial, me, dev_sec, ignore_mine=True):
    """Return (reason, detail) if `me` cannot start right now, else (None, None)."""
    for rec, kind in all_holders(serial):
        if ignore_mine and rec.get("lease_id") == me.lease_id:
            continue
        if expired(rec, dev_sec):
            continue
        other_excl = (kind == "owner") or rec.get("exclusive")
        if me.cls == "exclusive" or other_excl:
            if me.cls == "exclusive" and other_excl:
                label = "exclusive conflict"
            elif other_excl:
                label = "device in use"
            else:
                label = "waiting for concurrent users to drain"
            left = max(0, int(rec.get("hard_deadline", dev_sec)) - dev_sec)
            over = overdue(rec, dev_sec)
            when = ("overdue by %s" % fmt_dur(over)) if over else ("eta %s left" % fmt_dur(left))
            return (label, "%s holds %s (%s), %s"
                    % (rec.get("agent", "?"), rec.get("mode"), rec.get("task"), when))
    return None, None


# --------------------------------------------------------------- maintenance

def read_maintenance(serial):
    """Return the active maintenance record, or None.

    A record is only meaningful for the boot generation that wrote it. After a
    reboot /data/local/tmp survives but every lease is gone, so a stale record
    would keep the door closed forever. Compare boot_id and self-heal.
    """
    raw = dev_read(serial, paths(serial)["maint"])
    recs = _json_lines(raw)
    if not recs:
        return None
    rec = recs[-1]
    if rec.get("state") not in ("draining", "ready"):
        return None
    cur_boot = read_boot_id(serial)
    was_boot = rec.get("boot_id")
    if cur_boot and was_boot and cur_boot != was_boot:
        # The reboot we asked for already happened: the barrier has served its
        # purpose and must not block the new session.
        log_event(serial, "maintenance-completed", {
            "by": rec.get("agent"), "kind": rec.get("kind"),
            "reason": "device booted into a new generation",
        })
        dev_mv(serial, paths(serial)["maint"],
               "%s/%d_%s.json" % (paths(serial)["graveyard"], int(time.time()), rid(4)))
        dev_rm(serial, paths(serial)["owner"])
        for r in read_readers(serial):
            dev_rm(serial, paths(serial)["readers"] + "/" + r["_file"])
        return None
    if expired(rec, dev_now(serial)):
        # The agent asking for maintenance died before acting on it.
        why = expired(rec, dev_now(serial))
        log_event(serial, "maintenance-expired", {
            "by": rec.get("agent"), "kind": rec.get("kind"), "reason": why,
        })
        dev_mv(serial, paths(serial)["maint"],
               "%s/%d_%s.json" % (paths(serial)["graveyard"], int(time.time()), rid(4)))
        return None
    return rec


def live_holders(serial, dev_sec):
    return [(r, k) for r, k in all_holders(serial) if not expired(r, dev_sec)]


def maintenance_block(serial, me_lease_id=None):
    """Return a blocking message if a maintenance barrier is up."""
    m = read_maintenance(serial)
    if not m:
        return None
    if m.get("lease_id") and me_lease_id and m.get("lease_id") == me_lease_id:
        return None
    if m.get("state") == "draining":
        return ("maintenance in progress: %s is waiting to %s (started %s ago)"
                % (m.get("agent"), m.get("kind"),
                   fmt_age(age_of(m, dev_now(serial)))))
    return ("device closed for maintenance by %s (%s); not accepting new work"
            % (m.get("agent"), m.get("kind")))



def reclaim_dead(serial, me, dev_sec, verbose=True):
    """Move expired records to the graveyard. Returns number reclaimed."""
    p = paths(serial)
    reclaimed = 0
    o = read_owner(serial)
    if o and expired(o, dev_sec):
        why = expired(o, dev_sec)
        dev_mv(serial, p["owner"], "%s/%d_%s.json" % (p["graveyard"], int(time.time()), rid(4)))
        log_event(serial, "reclaim", {"by": me.agent, "reason": why,
                                      "previous": {k: o.get(k) for k in
                                                   ("agent", "task", "mode", "lease_id", "pid")}})
        if verbose:
            warn("reclaimed a dead lease from %s (%s)" % (o.get("agent", "?"), why))
        reclaimed += 1
    for r in read_readers(serial):
        why = expired(r, dev_sec)
        if why:
            dev_rm(serial, p["readers"] + "/" + r["_file"])
            if verbose:
                warn("dropped a dead concurrent holder %s (%s)" % (r.get("agent", "?"), why))
            reclaimed += 1
    return reclaimed


def try_claim(serial, me, dev_sec, verbose=True):
    """One shot at acquiring. Returns (True, None) or (False, reason)."""
    ensure_registry(serial)
    if me.cls != "maintenance":
        blocked = maintenance_block(serial, me.lease_id)
        if blocked:
            return False, blocked
    reclaim_dead(serial, me, dev_sec, verbose=verbose)
    reason, detail = conflict(serial, me, dev_sec)
    if reason:
        return False, "%s: %s" % (reason, detail)

    break_stale_gate(serial, dev_sec)
    if not enter_gate(serial, wait=GATE_WAIT):
        return False, "registry gate busy, retry shortly"
    try:
        # Everything below must be re-checked under the gate. The checks above
        # are an optimisation (avoid taking the gate when we will just fail);
        # they are NOT authoritative. A barrier or holder can appear in the
        # window between the check and the write.
        if me.cls != "maintenance":
            blocked = maintenance_block(serial, me.lease_id)
            if blocked:
                return False, blocked

        o = read_owner(serial)
        if o and expired(o, dev_sec):
            dev_mv(serial, paths(serial)["owner"],
                   "%s/%d_%s.json" % (paths(serial)["graveyard"], int(time.time()), rid(4)))
            o = None
        if o and (me.cls == "exclusive" or o.get("exclusive")):
            return False, "lost the race to %s (%s)" % (o.get("agent"), o.get("mode"))
        readers = [r for r in read_readers(serial) if not expired(r, dev_sec)]
        if me.cls == "exclusive" and readers:
            return False, "%d concurrent holder(s) still active" % len(readers)

        rec = me.record(dev_sec)
        if me.cls == "exclusive":
            dev_write(serial, paths(serial)["owner"],
                      json.dumps(rec, ensure_ascii=False) + "\n")
        else:
            dev_write(serial, "%s/%s.json" % (paths(serial)["readers"], me.lease_id),
                      json.dumps(rec, ensure_ascii=False) + "\n")
        log_event(serial, "acquire", {"lease_id": me.lease_id, "agent": me.agent,
                                      "mode": me.mode, "task": me.task,
                                      "priority": me.priority, "eta_sec": me.eta})
        mirror(serial, rec)
        return True, None
    finally:
        exit_gate(serial)


def higher_priority_ahead(serial, me):
    for e in queue_entries(serial):
        if e.get("lease_id") == me.lease_id:
            continue
        if int(e.get("priority", 0)) > me.priority:
            return e.get("agent", "?")
    return None


def release_record(serial, rec):
    """Give up a lease. Releasing must always eventually succeed, or the device
    leaks - but it must not mutate state outside the gate, because a barrier or
    another agent may be mid-critical-section.

    So: retry the gate patiently, and only as a last resort fall back to a
    conditional delete that re-verifies ownership immediately before removing.
    """
    p = paths(serial)
    if rec.get("class") == "exclusive" or rec.get("exclusive"):
        got = enter_gate(serial, wait=GATE_WAIT)
        if not got:
            # Wait longer: a normal critical section is milliseconds.
            got = enter_gate(serial, wait=GATE_WAIT * 2)
        try:
            cur = read_owner(serial)
            if cur and cur.get("lease_id") == rec.get("lease_id"):
                dev_rm(serial, p["owner"])
        finally:
            if got:
                exit_gate(serial)
            else:
                # Degraded path. Log it loudly: this is the only case where we
                # touch owner without the gate, and it means the gate itself is
                # stuck (e.g. a holder died inside it).
                warn("gate unavailable; released %s without it (check for a stale gate)"
                     % rec.get("lease_id"))
                log_event(serial, "release-degraded", {
                    "lease_id": rec.get("lease_id"), "agent": rec.get("agent"),
                    "reason": "could not enter the registry gate",
                })
    else:
        dev_rm(serial, "%s/%s.json" % (p["readers"], rec.get("lease_id")))


# --------------------------------------------------------------- commands

def cmd_env(args):
    info = {"adb": find_adb(), "registry_root": REG_ROOT, "local_mirror": LOCAL_STATE,
            "state_source": "MULTI_AGENT_DROID_DESK_STATE" if (
                os.environ.get("MULTI_AGENT_DROID_DESK_STATE") or "").strip() else "default",
            "agent": agent_name(), "host": host_name(), "devices": list_devices()}
    if args.json:
        print(json.dumps(info, ensure_ascii=False))
        return 0
    print("adb          : " + info["adb"])
    print("agent id     : " + info["agent"])
    print("registry     : %s  (on the device; shared by every agent that can reach it)" % REG_ROOT)
    print("state dir    : %s  (%s)" % (LOCAL_STATE, info["state_source"]))
    print("devices      : %d" % len(info["devices"]))
    for d in info["devices"]:
        print("  %-24s %-8s %s" % (d["serial"], d["state"], d["model"]))
    return 0


def render_device_line(serial, model, dev_sec):
    holders = all_holders(serial)
    live = [(r, k) for r, k in holders if not expired(r, dev_sec)]
    dead = [(r, k) for r, k in holders if expired(r, dev_sec)]
    q = queue_entries(serial)

    if not live:
        state = "FREE" if not dead else "STALE"
        line = "%-24s %-9s" % (serial, state)
        if dead:
            line += " reclaimable: " + ", ".join(
                "%s (%s)" % (r.get("agent"), expired(r, dev_sec)) for r, _ in dead)
        else:
            line += " available"
        out = [line]
    else:
        own = [r for r, k in live if k == "owner"]
        rd = [r for r, k in live if k == "reader"]
        if own:
            o = own[0]
            left = max(0, int(o.get("hard_deadline", dev_sec)) - dev_sec)
            over = overdue(o, dev_sec)
            held = dev_sec - int(o.get("heartbeat_at", dev_sec))
            progress = ("OVERDUE %s" % fmt_dur(over)) if over else ("eta %s" % fmt_dur(left))
            out = ["%-24s %-9s %-20s hb:%-7s %-14s %s"
                   % (serial, str(o.get("mode", "?")).upper(), _short(o.get("agent"), 20),
                      fmt_dur(held), progress, _short(o.get("task"), 34))]
            if o.get("note"):
                out.append("    note: " + _short(o["note"], 70))
        else:
            out = ["%-24s %-9s %d concurrent" % (serial, "SHARED", len(rd))]
            for r in rd:
                out.append("    %s | %-10s | %s" % (r.get("agent"), r.get("mode"),
                                                   _short(r.get("task"), 40)))
    for i, e in enumerate(q, 1):
        out.append("    queue[%d] p=%-2s %-11s %-22s eta=%-5s %s"
                   % (i, e.get("priority", 0), e.get("mode"), e.get("agent", "?"),
                      fmt_dur(e.get("eta_sec", 0)), _short(e.get("task"), 34)))

    m = read_maintenance(serial)
    if m:
        state = "CLOSED" if m.get("state") == "ready" else "DRAINING"
        banner = ("%-24s %-9s for %s by %s (since %s ago)"
                  % (serial, state, m.get("kind"), m.get("agent"),
                     fmt_age(age_of(m, dev_sec))))
        if m.get("reason"):
            banner += "  reason: " + _short(m.get("reason"), 40)
        out.insert(0, banner)
    return out


def _short(s, n):
    s = str(s or "-").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


# Compact projections for --json: every byte here is paid for on each call.
def _holder_brief(r, dev_sec):
    if not r:
        return None
    return {
        "lease": r.get("lease_id"),
        "agent": r.get("agent"),
        "mode": r.get("mode"),
        "task": r.get("task"),
        "eta_left": max(0, int(r.get("hard_deadline", dev_sec)) - dev_sec),
        "overdue": overdue(r, dev_sec),
        "stale": expired(r, dev_sec),
    }


def _queue_brief(e):
    return {"agent": e.get("agent"), "mode": e.get("mode"),
            "p": int(e.get("priority", 0)), "task": e.get("task")}


def _maint_brief(m):
    if not m:
        return None
    return {"kind": m.get("kind"), "state": m.get("state"),
            "agent": m.get("agent"), "reason": m.get("reason")}


def cmd_list(args):
    devs = online_devices()
    if not devs:
        die("no online Android device; it may be unplugged. Use wait-online to block until it returns.",
            EXIT_OFFLINE)
    dev_sec = dev_now(devs[0]["serial"])
    rows = []
    for d in devs:
        try:
            lines = render_device_line(d["serial"], d["model"], dev_sec)
        except SystemExit:
            lines = ["%-24s %-9s unreachable" % (d["serial"], "ERROR")]
        rows.extend(lines)
    if args.json:
        payload = []
        for d in devs:
            holders = all_holders(d["serial"])
            payload.append({
                "serial": d["serial"], "model": d["model"],
                "maintenance": read_maintenance(d["serial"]),
                "holders": [{"agent": r.get("agent"), "mode": r.get("mode"),
                             "task": r.get("task"), "lease_id": r.get("lease_id"),
                             "expired": expired(r, dev_sec)} for r, _ in holders],
                "queue": [{"agent": e.get("agent"), "mode": e.get("mode"),
                           "priority": e.get("priority"), "task": e.get("task")}
                          for e in queue_entries(d["serial"])],
            })
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    print("\n".join(rows))
    return 0


def cmd_status(args):
    d = pick_device(args)
    s = d["serial"]
    dev_sec = dev_now(s)
    o = read_owner(s)
    readers = read_readers(s)
    q = queue_entries(s)
    m = read_maintenance(s)
    if args.json:
        # compact projection: agents do not need cwd/pid/host/long timestamps
        print(json.dumps({
            "serial": s,
            "maintenance": _maint_brief(m),
            "owner": _holder_brief(o, dev_sec) if o else None,
            "readers": [_holder_brief(r, dev_sec) for r in readers],
            "queue": [_queue_brief(e) for e in q],
        }, ensure_ascii=False))
        return 0
    print("device : %s  (%s)" % (s, d["model"]))
    if m:
        print("MAINT  : %s - %s for %s (since %s ago)%s"
              % ("CLOSED" if m.get("state") == "ready" else "DRAINING",
                 m.get("kind"), m.get("agent"),
                 fmt_age(age_of(m, dev_sec)),
                 "\n         reason: " + m["reason"] if m.get("reason") else ""))
        print("         nobody may acquire until this clears")
    if not o and not readers:
        print("state  : FREE" if not m else "state  : no holders (door closed)")
    if o:
        why = expired(o, dev_sec)
        print("state  : %s%s" % (o.get("mode"), "  [STALE: %s]" % why if why else ""))
        print("holder : %s  lease=%s" % (o.get("agent"), o.get("lease_id")))
        print("task   : %s" % o.get("task"))
        over = overdue(o, dev_sec)
        remaining = max(0, int(o.get("hard_deadline", dev_sec)) - dev_sec)
        print("timing : heartbeat %s ago (ttl %ss), declared eta %s, %s"
              % (fmt_age(dev_sec - int(o.get("heartbeat_at", dev_sec))), o.get("ttl"),
                 fmt_dur(o.get("eta_sec", 0)),
                 ("overdue by %s, ask them to wrap up" % fmt_dur(over)) if over
                 else ("%s left in the estimate" % fmt_dur(remaining))))
        print("origin : %s pid=%s cwd=%s" % (o.get("host"), o.get("pid"), o.get("cwd")))
        if o.get("note"):
            print("note   : %s" % o["note"])
    if readers:
        print("concurrent holders:")
        for r in readers:
            why = expired(r, dev_sec)
            print("  - %-24s %-10s %s%s" % (r.get("agent"), r.get("mode"), _short(r.get("task"), 40),
                                            "  [STALE: %s]" % why if why else ""))
    if q:
        print("queue:")
        acc = 0
        for i, e in enumerate(q, 1):
            acc += int(e.get("eta_sec", 0))
            print("  [%d] p=%-2s %-11s %-24s eta=%-5s ~%s wait  %s"
                  % (i, e.get("priority", 0), e.get("mode"), e.get("agent", "?"),
                     fmt_dur(e.get("eta_sec", 0)), fmt_dur(acc), _short(e.get("task"), 30)))
    else:
        print("queue  : empty")
    return 0


def _announce_acquired(me, serial, extra=""):
    """One line. The agent already knows the lease id; do not echo commands."""
    print("OK %s %s %s eta=%s%s"
          % (me.lease_id, me.mode, "excl" if me.cls == "exclusive" else "conc",
             fmt_dur(me.eta), extra))


def acquire_from_pool(args):
    """Take any device from a named pool, the first free one, else queue.

    Availability wins by default: an agent that already used a pool device gets
    it back when it is free (no re-provisioning), but is moved to any other free
    member rather than waiting. `--sticky` inverts that and waits for its own
    device instead, which matters when the device holds state the agent needs.

    The queue is a host-side poll loop across the pool's members, not a
    per-device queue: a waiter does not care *which* device frees up.
    """
    name = args.pool
    agent = args.agent or agent_name()
    pool = pool_get(name)
    devs, problems = pool_devices(pool)
    if problems:
        die("pool %r is not usable:\n  %s" % (name, "\n  ".join(problems)))
    if not devs:
        die("pool %r resolves to no online device" % name)

    limit = args.wait if args.wait is not None else DEFAULT_WAIT
    sticky = bool(getattr(args, "sticky", False)) or bool(pool.get("sticky_default"))
    t0 = time.time()
    attempt = 0
    announced = False
    tried = []          # remember order so a timed-out call explains itself

    while True:
        # Re-resolve every round: devices come and go while queued.
        live, _ = pool_devices(pool)

        # Sticky means "my device or nothing": restricting the candidate list is
        # what makes it real, because the loop below claims from whatever is
        # free. Without this, sticky read as True and still took another device.
        candidates = live
        if sticky:
            aff = pool_affinity(agent, name)
            if aff:
                candidates = [d for d in live if d["serial"] == aff.get("serial")]
                if not candidates:
                    # the remembered device is no longer in the pool (renamed or
                    # removed): fall back rather than wait forever on a ghost
                    warn("sticky device %s is no longer in pool %s; ignoring stickiness"
                         % (aff.get("serial"), name))
                    candidates = live
                    sticky = False

        for d in candidates:
            s = d["serial"]
            me = Lease(s, args.mode, args.task, args.eta, args.priority,
                       agent, args.ttl, args.note)
            try:
                ensure_registry(s)
                dev_sec = dev_now(s)
                ok, reason = try_claim(s, me, dev_sec, verbose=False)
            except (Problem, SystemExit):
                continue          # vanished between probe and claim
            if ok:
                pool_remember(agent, name, s)
                if args.json:
                    print(json.dumps({"ok": True, "lease": me.lease_id, "serial": s,
                                      "pool": name, "mode": me.mode,
                                      "excl": me.cls == "exclusive", "eta": me.eta,
                                      "waited": int(time.time() - t0)},
                                     ensure_ascii=False))
                else:
                    _announce_acquired(me, s,
                                       "  from pool %s%s" % (
                                           name,
                                           ("  waited %s" % fmt_dur(time.time() - t0))
                                           if attempt else ""))
                return 0
            tried.append((s, reason))

        # --- nothing claimable this round
        if args.wait is not None and args.wait <= 0:
            busy = "; ".join("%s: %s" % (s, r) for s, r in tried) or "all members busy"
            if args.json:
                print(json.dumps({"ok": False, "reason": busy, "pool": name},
                                 ensure_ascii=False))
            else:
                print("BUSY pool %s - %s" % (name, busy))
            return EXIT_BUSY

        if not announced:
            announced = True
            if not args.json:
                detail = ("its own device is busy and --sticky was given"
                          if sticky else "every member is taken")
                print("QUEUED pool %s (%s, %d device%s)"
                      % (name, detail, len(live), "" if len(live) == 1 else "s"),
                      file=sys.stderr)

        delay = min(3 * (1.4 ** min(attempt, 5)), 20) + random.uniform(0, 1.0)
        remaining = limit - (time.time() - t0)
        if remaining <= 0:
            busy = "; ".join("%s: %s" % (s, r) for s, r in tried[-4:]) or "all members busy"
            if args.json:
                print(json.dumps({"ok": False, "reason": "wait timeout", "pool": name},
                                 ensure_ascii=False))
            else:
                print("TIMEOUT after %s - pool %s still busy (%s)"
                      % (fmt_dur(limit), name, busy), file=sys.stderr)
                print("  nothing was taken. Re-run with a larger --wait, or --wait 0.",
                      file=sys.stderr)
            return EXIT_BUSY
        try:
            time.sleep(min(delay, remaining))
        except KeyboardInterrupt:
            print("\ncancelled while queued, nothing held", file=sys.stderr)
            return 130
        attempt += 1
        tried = []


def cmd_acquire(args):
    if getattr(args, "pool", None):
        return acquire_from_pool(args)
    d = pick_device(args)
    s = d["serial"]
    me = Lease(s, args.mode, args.task, args.eta, args.priority, args.agent, args.ttl, args.note)
    ensure_registry(s)
    dev_sec = dev_now(s)

    if me.cls == "concurrent" and not args.json:
        # concurrent holders are cheap; say so explicitly so nobody thinks they must wait
        pass

    ok, reason = try_claim(s, me, dev_sec)
    if ok:
        if args.json:
            print(json.dumps({"ok": True, "lease": me.lease_id, "mode": me.mode,
                              "excl": me.cls == "exclusive", "eta": me.eta},
                             ensure_ascii=False))
        else:
            _announce_acquired(me, s)
        return 0

    if args.wait is not None and args.wait <= 0:
        if args.json:
            print(json.dumps({"ok": False, "reason": reason}, ensure_ascii=False))
        else:
            print("BUSY %s" % reason)
        return EXIT_BUSY

    # ---- queue up and poll
    if me.cls == "exclusive" and me.priority >= 70:
        dev_write(s, paths(s)["preempt"],
                  json.dumps({"by": me.agent, "priority": me.priority,
                              "lease_id": me.lease_id, "at": dev_sec}, ensure_ascii=False) + "\n")

    qname = queue_add(s, {
        "lease_id": me.lease_id, "agent": me.agent, "mode": me.mode, "class": me.cls,
        "task": me.task, "priority": me.priority, "eta_sec": me.eta,
        "heartbeat_at": dev_sec, "ttl": me.ttl, "host": host_name(), "pid": os.getpid(),
        "cwd": os.getcwd(), "note": me.note,
    })
    if not args.json:
        # one stderr line: the agent already knows it is waiting and for how long
        print("QUEUED %s (p=%s eta=%s)" % (reason, me.priority, fmt_dur(me.eta)),
              file=sys.stderr)

    limit = args.wait if args.wait is not None else DEFAULT_WAIT
    t0 = time.time()
    attempt = 0
    try:
        while True:
            delay = min(5 * (1.45 ** min(attempt, 6)), 30) + random.uniform(0, 1.5)
            remaining = limit - (time.time() - t0)
            if remaining <= 0:
                queue_drop(s, qname)
                log_event(s, "abandon", {"lease_id": me.lease_id, "agent": me.agent, "task": me.task})
                if args.json:
                    print(json.dumps({"ok": False, "reason": "wait timeout"},
                                     ensure_ascii=False))
                else:
                    print("TIMEOUT after %s - %s" % (fmt_dur(limit), reason), file=sys.stderr)
                    print("  nothing was taken. Re-run with a larger --wait, or --wait 0 to fail fast.",
                          file=sys.stderr)
                return EXIT_BUSY
            time.sleep(min(delay, remaining))
            attempt += 1

            ahead = higher_priority_ahead(s, me)
            if ahead:
                if not args.json and attempt % 4 == 1:
                    print("  still waiting: %s (higher priority) is ahead in the queue" % ahead,
                          file=sys.stderr)
                continue

            dev_sec = dev_now(s)
            ok, reason = try_claim(s, me, dev_sec, verbose=False)
            if ok:
                queue_drop(s, qname)
                if args.json:
                    print(json.dumps({"ok": True, "lease": me.lease_id, "mode": me.mode,
                                      "excl": me.cls == "exclusive", "eta": me.eta,
                                      "waited": int(time.time() - t0)}, ensure_ascii=False))
                else:
                    _announce_acquired(me, s, "  waited %s" % fmt_dur(time.time() - t0))
                return 0

            if attempt % 3 == 0:
                queue_add_refresh(s, qname, me, dev_sec)
    except KeyboardInterrupt:
        queue_drop(s, qname)
        print("\ncancelled from queue, nothing held", file=sys.stderr)
        return 130


def queue_add_refresh(serial, name, me, dev_sec):
    try:
        dev_write(serial, paths(serial)["queue"] + "/" + name,
                  json.dumps({
                      "lease_id": me.lease_id, "agent": me.agent, "mode": me.mode,
                      "class": me.cls, "task": me.task, "priority": me.priority,
                      "eta_sec": me.eta, "heartbeat_at": dev_sec, "ttl": me.ttl,
                      "host": host_name(), "pid": os.getpid(), "cwd": os.getcwd(),
                      "note": me.note, "waiting": True,
                  }, ensure_ascii=False) + "\n")
    except SystemExit:
        pass


def _find_my_record(serial, lease_id):
    for rec, kind in all_holders(serial):
        if rec.get("lease_id") == lease_id:
            return rec, kind
    return None, None


def cmd_heartbeat(args):
    d = pick_device(args)
    s = d["serial"]
    dev_sec = dev_now(s)
    rec, kind = _find_my_record(s, args.lease) if args.lease else (None, None)
    if not args.lease:
        # no id given: adopt whatever is ours
        mine = [(r, k) for r, k in all_holders(s)
                if r.get("agent") == (args.agent or agent_name())]
        if len(mine) == 1:
            rec, kind = mine[0]
        elif not mine:
            die("no lease on %s belongs to %s; pass --lease" % (s, args.agent or agent_name()),
                EXIT_BUSY)
        else:
            die("several leases on %s are mine; pass --lease" % s, EXIT_BUSY)

    if not rec:
        print("LOST: lease %s no longer holds %s (someone reclaimed it)" % (args.lease, s),
              file=sys.stderr)
        return EXIT_STALE

    # A lease that already lapsed may have been reclaimed by anyone. Refusing to
    # revive it keeps the contract honest: you are only guaranteed the device
    # while you keep heartbeating. Without this, a stalled agent could come back
    # and silently extend a lease others were entitled to take.
    why = expired(rec, dev_sec)
    if why:
        print("LOST: lease %s expired (%s). The device was released while you were away; "
              "take it again with a new acquire." % (rec.get("lease_id"), why),
              file=sys.stderr)
        log_event(s, "heartbeat-after-expiry", {
            "lease_id": rec.get("lease_id"), "agent": rec.get("agent"), "reason": why,
        })
        return EXIT_STALE

    if args.extend:
        rec["eta_sec"] = int(rec.get("eta_sec", 0)) + int(args.extend)
        rec["hard_deadline"] = dev_sec + rec["eta_sec"] + ETA_GRACE
    rec["heartbeat_at"] = dev_sec
    path = (paths(s)["owner"] if kind == "owner"
            else "%s/%s.json" % (paths(s)["readers"], rec.get("lease_id")))
    dev_write(s, path, json.dumps(rec, ensure_ascii=False) + "\n")
    if kind == "owner":
        mirror(s, rec)

    preempt = None
    raw = dev_read(s, paths(s)["preempt"])
    if raw:
        j = _json_lines(raw)
        if j:
            cand = j[-1]
            if int(cand.get("priority", 0)) > int(rec.get("priority", 0)):
                preempt = cand

    out = {"ok": True, "lease_id": rec.get("lease_id"), "eta_sec": rec.get("eta_sec"),
           "class": rec.get("class")}
    if preempt:
        out["preempt_requested_by"] = preempt.get("by")
        out["preempt_kind"] = preempt.get("mode") or preempt.get("kind")
    if args.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print("HEARTBEAT ok  lease=%s  eta=%s" % (rec.get("lease_id"), fmt_dur(rec.get("eta_sec", 0))))
        if preempt and preempt.get("mode") == "maintenance":
            print("STOP SOON: %s is waiting to %s this device (%s)."
                  % (preempt.get("by"), preempt.get("kind"), preempt.get("reason") or "no reason given"))
            print("  Your session will not survive it. Finish at the next safe point and release")
            print("  NOW, or the operator will interrupt you.")
        elif preempt:
            print("WRAP UP: %s (priority %s) is waiting for this device. "
                  "Reach a safe stopping point and release." % (preempt.get("by"), preempt.get("priority")))
    return 0


def cmd_release(args):
    d = pick_device(args)
    s = d["serial"]
    holders = all_holders(s)

    targets = []
    if args.lease:
        targets = [(r, k) for r, k in holders if r.get("lease_id") == args.lease]
        if not targets:
            print("nothing to release: lease %s is not on %s" % (args.lease, s), file=sys.stderr)
            return 0
    elif args.any:
        targets = holders
    else:
        me = args.agent or agent_name()
        targets = [(r, k) for r, k in holders if r.get("agent") == me]
        if not targets and not args.force:
            die("no lease on %s belongs to %s. Use --lease <id>, --any, or --force."
                % (s, me), EXIT_BUSY)

    if not targets:
        if not args.json:
            print("already free on %s" % s)
        return 0

    dev_sec = dev_now(s)
    for rec, kind in targets:
        if not args.force and args.lease and rec.get("lease_id") != args.lease:
            continue
        outcome = args.outcome
        if kind == "owner" and not expired(rec, dev_sec) and not args.force and not args.lease:
            warn("force-releasing %s/%s" % (rec.get("agent"), rec.get("lease_id")))
        release_record(s, rec)
        log_event(s, "release", {
            "lease_id": rec.get("lease_id"), "agent": rec.get("agent"), "mode": rec.get("mode"),
            "outcome": outcome, "note": args.note or "",
            "held_sec": dev_sec - int(rec.get("started_at", dev_sec)),
        })
        if kind == "owner":
            mirror(s, None)
            dev_rm(s, paths(s)["preempt"])
        if not args.json:
            print("RELEASED %s (%s) on %s  held %s  outcome=%s"
                  % (rec.get("lease_id"), rec.get("agent"), s,
                     fmt_dur(dev_sec - int(rec.get("started_at", dev_sec))), outcome))

    q = queue_entries(s)
    nxt = q[0] if q else None
    if args.json:
        print(json.dumps({"ok": True,
                          "released": [r.get("lease_id") for r, _ in targets],
                          "next": _queue_brief(nxt) if nxt else None},
                         ensure_ascii=False))
    elif nxt:
        print("next in queue: %s (%s, p=%s) - it picks the device up on its next poll"
              % (nxt.get("agent"), nxt.get("mode"), nxt.get("priority")))
    return 0


def cmd_steal(args):
    d = pick_device(args)
    s = d["serial"]
    dev_sec = dev_now(s)
    holders = all_holders(s)
    if holders and not args.force:
        die("%s is held by %s; pass --force to take it over (this interrupts their work)"
            % (s, ", ".join("%s/%s" % (r.get("agent"), r.get("mode")) for r, _ in holders)),
            EXIT_BUSY)
    for rec, kind in holders:
        prev = {k: rec.get(k) for k in ("agent", "mode", "task", "lease_id")}
        release_record(s, rec)
        log_event(s, "steal", {"by": args.agent or agent_name(), "from": prev, "task": args.task})
        if not args.json:
            print("took the device from %s (%s)" % (prev.get("agent"), prev.get("mode")))
    me = Lease(s, args.mode, args.task, args.eta, args.priority, args.agent, args.ttl, args.note)
    ok, reason = try_claim(s, me, dev_sec)
    if not ok:
        die("steal failed: " + reason, EXIT_BUSY)
    if args.json:
        print(json.dumps({"ok": True, "lease": me.lease_id, "mode": me.mode},
                         ensure_ascii=False))
    else:
        _announce_acquired(me, s)
    return 0


def cmd_cancel(args):
    d = pick_device(args)
    s = d["serial"]
    removed = 0
    for e in queue_entries(s):
        if args.lease and e.get("lease_id") != args.lease:
            continue
        if not args.lease and e.get("agent") != (args.agent or agent_name()):
            continue
        queue_drop(s, e["_file"])
        removed += 1
        print("cancelled queue entry %s (%s/%s)" % (e["_file"], e.get("agent"), e.get("task")))
    if not removed:
        print("no matching queue entry")
    return 0


def cmd_run(args):
    """acquire -> run an arbitrary host command -> always release.

    A wrapper cannot promise its inner command stays quiet, so `run` never prints
    "one short line" - it prints at most three: the acquire line, the release
    line, and (stderr only) one line saying what is about to run. With --json,
    stdout carries exactly one object - the summary, emitted after the work
    finishes - and the wrapped command's own stdout is redirected to stderr so a
    parser never sees it. That keeps `run --json` usable inside scripts without
    silently discarding the output you were collecting.
    """
    d = pick_device(args)
    s = d["serial"]
    cmd = list(args.command or [])
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        die("nothing to run: desk.py run ... -- <command>")

    def _inner(quiet):
        """Nest the inner acquire/release so their chatter cannot pollute ours."""
        return contextlib.redirect_stdout(io.StringIO()) if quiet else contextlib.nullcontext()

    ns = argparse.Namespace(device=s, mode=args.mode, task=args.task, eta=args.eta,
                            priority=args.priority, agent=args.agent, ttl=args.ttl,
                            note=args.note, wait=args.wait, json=False)
    with _inner(args.json):
        rc = cmd_acquire(ns)
    if rc != 0:
        return rc
    rec, kind = None, None
    for r, k in all_holders(s):
        if r.get("agent") == (args.agent or agent_name()):
            rec, kind = r, k
            break
    lease_id = (rec or {}).get("lease_id")
    started = int((rec or {}).get("started_at") or time.time())
    env = dict(os.environ)
    env["ANDROID_SERIAL"] = s
    env["LEASE_ID"] = str(lease_id or "")
    env["LEASE_MODE"] = args.mode
    code = 1
    try:
        print("--- lease %s holds %s; running: %s" % (lease_id, s, " ".join(cmd)), file=sys.stderr)
        # In json mode fd 1 is reserved for the single summary object, so the
        # wrapped command's stdout is moved to fd 2 rather than interleaved with
        # it. Losing it would be worse; mixing it in would make --json unparsable.
        code = subprocess.run(
            cmd, env=env, stdout=(sys.stderr if args.json else None)).returncode
    finally:
        try:
            with _inner(args.json):
                cmd_release(argparse.Namespace(device=s, lease=lease_id, agent=args.agent,
                                               outcome="ok" if code == 0 else "fail",
                                               note="auto-release from run", force=True,
                                               any=lease_id is None, json=False))
        except SystemExit:
            pass
        if args.json:
            # One line, after the fact: a machine caller gets the ids and, in the
            # same object, the rc it would otherwise have to infer from $?.
            print(json.dumps({"ok": code == 0, "lease": lease_id, "device": s,
                              "held_sec": int(time.time()) - started,
                              "outcome": "ok" if code == 0 else "fail", "rc": code},
                             ensure_ascii=False))
    return code


def cmd_maintain(args):
    """Drain every holder, then perform a device-wide disruptive operation.

    Order matters: the door closes FIRST, then we wait for existing work to
    finish. If we waited first, new jobs would keep arriving and the drain
    would never complete.
    """
    d = pick_device(args)
    s = d["serial"]
    ensure_registry(s)

    p = paths(s)
    if args.cancel:
        # --kind is not required for --cancel: the barrier already records what
        # the operation was, so demanding it would just be a flag that has no
        # effect. The id in --lease is what identifies the barrier.
        m = read_maintenance(s)
        if not m:
            print("no maintenance in progress on %s" % s)
            return 0
        if args.lease and m.get("lease_id") != args.lease:
            die("maintenance on %s belongs to %s, not %s"
                % (s, m.get("agent"), args.lease), EXIT_BUSY)
        dev_mv(s, p["maint"], "%s/%d_%s.json" % (p["graveyard"], int(time.time()), rid(4)))
        log_event(s, "maintenance-cancelled", {"by": args.agent or agent_name(),
                                              "was": m.get("agent"), "kind": m.get("kind")})
        print("cancelled maintenance on %s; the device accepts work again" % s)
        return 0

    if not args.kind:
        # Not a business exit code: this is a usage error, same as argparse
        # would raise for any other missing required flag.
        die("--kind is required (one of: %s)" % ", ".join(sorted(MAINTENANCE_KINDS)))

    kind = args.kind
    if kind not in MAINTENANCE_KINDS:
        die("unknown --kind %r; choose one of: %s" % (kind, ", ".join(sorted(MAINTENANCE_KINDS))))

    agent = args.agent or agent_name()
    lease_id = "maint-%s-%s" % (time.strftime("%H%M%S"), rid(4))
    dev_sec = dev_now(s)

    rec = {
        "lease_id": lease_id,
        "kind": kind,
        "state": "draining",
        "agent": agent,
        "host": host_name(),
        "pid": os.getpid(),
        "reason": args.reason or "",
        # Device clock, like every other record in the registry. Mixing clock
        # domains here would make expired() misjudge barriers on any device
        # whose clock differs from the host (emulators, drifting phones).
        "started_at": dev_sec,
        "heartbeat_at": dev_sec,
        "ttl": max(args.ttl, 600),
        "eta_sec": args.eta,
        "hard_deadline": dev_sec + args.wait + 300,
        "boot_id": read_boot_id(s),
        "cwd": os.getcwd(),
    }

    # --- 1. close the door (under the gate, so no acquire slips in between)
    break_stale_gate(s, dev_sec)
    if not enter_gate(s, wait=GATE_WAIT):
        die("registry gate busy; retry", EXIT_BUSY)
    try:
        existing = read_maintenance(s)
        if existing and not args.force:
            die("%s is already draining for %s by %s; wait or pass --force"
                % (s, existing.get("kind"), existing.get("agent")), EXIT_BUSY)
        dev_write(s, p["maint"], json.dumps(rec, ensure_ascii=False) + "\n")
        # tell holders to wrap up rather than letting them run to their ETA
        dev_write(s, p["preempt"], json.dumps({
            "by": agent, "priority": 999, "lease_id": lease_id, "at": dev_sec,
            "kind": kind, "reason": "maintenance", "mode": "maintenance",
        }, ensure_ascii=False) + "\n")
    finally:
        exit_gate(s)
    log_event(s, "maintenance-begin", {"by": agent, "kind": kind, "lease_id": lease_id,
                                      "reason": args.reason or ""})

    if not args.json:
        print("closed %s for %s (draining)" % (s, kind))
        print("  new acquires are refused from now on; waiting for existing work to finish")

    # --- 2. wait for existing holders to finish
    deadline = time.time() + args.wait
    last_report = 0.0
    while True:
        dev_sec = dev_now(s)
        holders = [(r, k) for r, k in live_holders(s, dev_sec)
                   if r.get("lease_id") != args.lease]
        if not holders:
            break
        if args.force:
            if not args.json:
                print("  --force: interrupting %d holder(s)" % len(holders))
            for r, k in holders:
                target = (p["owner"] if k == "owner"
                          else "%s/%s.json" % (p["readers"], r.get("lease_id")))
                dev_mv(s, target, "%s/%d_%s.json" % (p["graveyard"], int(time.time()), rid(4)))
                log_event(s, "maintenance-evicted", {
                    "by": agent, "victim": r.get("agent"), "mode": r.get("mode"),
                    "task": r.get("task"), "kind": kind})
                if not args.json:
                    print("    evicted %s (%s)" % (r.get("agent"), r.get("mode")))
            break
        if time.time() >= deadline:
            dev_mv(s, p["maint"], "%s/%d_%s.json" % (p["graveyard"], int(time.time()), rid(4)))
            dev_rm(s, p["preempt"])
            log_event(s, "maintenance-abandon", {"by": agent, "kind": kind,
                                                "reason": "drain timeout",
                                                "blocked_by": [r.get("agent") for r, _ in holders]})
            msg = ("cannot %s: %s did not finish within %ss. The device is open again; "
                   "nothing was changed." % (kind, ", ".join(str(r.get("agent")) for r, _ in holders),
                                             args.wait))
            if args.json:
                print(json.dumps({"ok": False, "reason": msg,
                                  "holders": [r.get("agent") for r, _ in holders]},
                                 ensure_ascii=False))
            else:
                print(msg, file=sys.stderr)
                print("  use a longer --wait, or --force to interrupt them", file=sys.stderr)
            return EXIT_BUSY

        if not args.json and time.time() - last_report > 15:
            last_report = time.time()
            print("  waiting on %d: %s" % (
                len(holders),
                ", ".join("%s(%s, %s left)" % (
                    r.get("agent"), r.get("mode"),
                    fmt_dur(max(0, int(r.get("hard_deadline", dev_sec)) - dev_sec)))
                    for r, _ in holders)), file=sys.stderr)
        time.sleep(3)

    # --- 3. mark ready and act
    rec["state"] = "ready"
    rec["heartbeat_at"] = dev_now(s)
    dev_write(s, p["maint"], json.dumps(rec, ensure_ascii=False) + "\n")
    log_event(s, "maintenance-ready", {"by": agent, "kind": kind, "lease_id": lease_id})

    if args.hold:
        if args.json:
            print(json.dumps({"ok": True, "drained": True, "held": True,
                              "lease_id": lease_id, "kind": kind}, ensure_ascii=False))
        else:
            print("DRAINED %s for %s. Door stays closed (--hold)." % (s, kind))
            print("  run it yourself, then:  desk.py maintain --device %s --cancel --lease %s"
                  % (s, lease_id))
        return 0

    rc = run_maintenance_action(s, kind, args)
    if rc != 0:
        rec["state"] = "draining"
        dev_write(s, p["maint"], json.dumps(rec, ensure_ascii=False) + "\n")
        die("maintenance action failed (rc=%s); device left closed for safety. "
            "Clear it with: maintain --cancel --lease %s" % (rc, lease_id), EXIT_MAINTENANCE)

    if args.dry_run:
        # nothing actually happened, so the device is unchanged: reopen it
        dev_mv(s, p["maint"], "%s/%d_%s.json" % (p["graveyard"], int(time.time()), rid(4)))
        dev_rm(s, p["preempt"])
        log_event(s, "maintenance-dry-run", {"by": agent, "kind": kind, "lease_id": lease_id})
        if args.json:
            print(json.dumps({"ok": True, "drained": True, "dry_run": True,
                              "door": "reopened"}, ensure_ascii=False))
        else:
            print("DRY RUN complete on %s. Nothing was changed; door reopened." % s)
        return 0

    reboots = kind in ("reboot", "recovery", "bootloader", "shutdown", "wipe")
    if reboots:
        # the record must survive: it keeps everyone out until the new boot
        dev_rm(s, p["owner"])
        for r in read_readers(s):
            dev_rm(s, p["readers"] + "/" + r["_file"])
        log_event(s, "maintenance-done", {"by": agent, "kind": kind, "lease_id": lease_id})
        if args.json:
            print(json.dumps({"ok": True, "drained": True, "acted": kind,
                              "door": "closed until the next boot"}, ensure_ascii=False))
        else:
            print("DONE %s is %s. Door stays closed until it boots again." % (s, kind))
            print("  every agent's session is gone. They will see the device as FREE after boot.")
        return 0

    # non-boot action: the device is still the same generation, reopen now
    dev_mv(s, p["maint"], "%s/%d_%s.json" % (p["graveyard"], int(time.time()), rid(4)))
    dev_rm(s, p["preempt"])
    log_event(s, "maintenance-done", {"by": agent, "kind": kind, "lease_id": lease_id})
    if args.json:
        print(json.dumps({"ok": True, "drained": True, "acted": kind, "door": "reopened"},
                         ensure_ascii=False))
    else:
        print("DONE %s on %s. Door reopened." % (kind, s))
    return 0


def run_maintenance_action(serial, kind, args):
    """Issue the disruptive command. Returns 0 on success."""
    if kind == "custom":
        if not args.command:
            die("--kind custom needs --command '<shell command>'")
        rc, out, err = sh(serial, args.command, timeout=args.timeout)
        print((out or "").strip() or (err or "").strip())
        return rc

    if not args.dry_run:
        pass
    if kind == "reboot":
        cmd = "reboot"
        if args.boot_mode:
            cmd = "reboot %s" % args.boot_mode
    elif kind == "shutdown":
        cmd = "reboot -p"
    elif kind == "recovery":
        cmd = "reboot recovery"
    elif kind == "bootloader":
        cmd = "reboot bootloader"
    elif kind == "wipe":
        cmd = "reboot wipe"
    elif kind == "remount":
        cmd = "mount -o rw,remount /system 2>/dev/null || mount -o rw,remount /"
    else:
        die("unsupported kind " + kind)

    if args.dry_run:
        print("[dry-run] would run on %s: %s" % (serial, cmd))
        return 0

    rc, out, err = adb(["-s", serial, "shell", cmd], timeout=args.timeout)
    msg = ((out or "") + (err or "")).strip()
    if msg:
        print(msg)
    # a reboot drops the connection, which adb reports as an error; don't treat that as failure
    if kind in ("reboot", "shutdown", "recovery", "bootloader", "wipe"):
        return 0
    return rc


def cmd_maintenance_status(args):
    devs = [pick_device(args)] if args.device else online_devices()
    for d in devs:
        m = read_maintenance(d["serial"])
        if args.json:
            print(json.dumps({"serial": d["serial"], "maintenance": m}, ensure_ascii=False))
        elif not m:
            print("%s: no maintenance barrier" % d["serial"])
        else:
            print("%s: %s for %s by %s (since %s ago)%s"
                  % (d["serial"], m.get("kind"), m.get("state"), m.get("agent"),
                     fmt_age(age_of(m, dev_now(d["serial"]))),
                     "\n    reason: " + m["reason"] if m.get("reason") else ""))
    return 0


def cmd_gc(args):
    devs = [pick_device(args)] if args.device else online_devices()
    if not devs:
        die("no online Android device; it may be unplugged. Use wait-online to block until it returns.",
            EXIT_OFFLINE)
    for d in devs:
        s = d["serial"]
        dev_sec = dev_now(s)
        acted = False
        for e in queue_entries(s):
            if dev_sec - int(e.get("heartbeat_at", 0) or 0) > max(DEFAULT_TTL * 4, 900):
                queue_drop(s, e["_file"])
                print("%s: dropped abandoned waiter %s (%s)" % (s, e["_file"], e.get("agent")))
                acted = True
        for r in read_readers(s):
            if expired(r, dev_sec):
                dev_rm(s, paths(s)["readers"] + "/" + r["_file"])
                print("%s: dropped dead concurrent holder %s" % (s, r.get("agent")))
                acted = True
        sh(s, "find %s -name '*.json' -mtime +3 -delete 2>/dev/null; echo __OK__"
           % shell_quote(paths(s)["graveyard"]), timeout=25)
        if not acted:
            print("%s: clean" % s)
    return 0


def cmd_wait_online(args):
    """Block until a device is usable again. Survives unplug / reboot / sleep.

    This is the answer to "the device went away mid-task": nothing in the
    registry is lost while a device is unplugged, so waiting is correct. Do not
    poll `list` yourself - one call here is cheaper and knows about every state
    (absent, offline, unauthorized, still booting).
    """
    hint = args.device
    deadline = time.time() + args.timeout if args.timeout else None
    t0 = time.time()
    last_note = 0.0

    while True:
        devs = list_devices()
        usable = [d for d in devs if d["state"] == "device"]
        target = None
        if usable:
            try:
                target = resolve_device(hint, quiet=True)
            except SystemExit as e:
                if e.code != EXIT_OFFLINE:
                    raise
                # Distinguish "that name is wrong" from "it is unplugged".
                # Waiting cannot fix a typo, so fail immediately in that case.
                if not _could_be_offline(hint):
                    if args.json:
                        print(json.dumps({"ok": False, "reason": "no such device"},
                                         ensure_ascii=False))
                    else:
                        print("no attached device matches '%s'; waiting will not help."
                              % hint, file=sys.stderr)
                        print(_dev_table(usable), file=sys.stderr)
                    return EXIT_OFFLINE
                target = None
        if target is not None:
            # online is not the same as ready: after a reboot adb answers while
            # the framework is still starting, and installs fail confusingly.
            if args.ready:
                rc, out, _ = sh(target["serial"], "getprop sys.boot_completed 2>/dev/null", timeout=10)
                if (out or "").strip() != "1":
                    target = None
            if target is not None:
                msg = "%s is online (%s)" % (target["serial"], target["model"] or "?")
                if args.json:
                    print(json.dumps({"ok": True, "serial": target["serial"],
                                      "model": target["model"],
                                      "waited": int(time.time() - t0)}, ensure_ascii=False))
                else:
                    print("%s after %s" % (msg, fmt_dur(time.time() - t0)))
                return 0

        if deadline and time.time() >= deadline:
            if args.json:
                print(json.dumps({"ok": False, "reason": "timeout",
                                  "devices": devs}, ensure_ascii=False))
            else:
                print("TIMEOUT after %s: device did not come back" % fmt_dur(args.timeout),
                      file=sys.stderr)
                if devs:
                    print(_dev_table(devs), file=sys.stderr)
            return EXIT_OFFLINE

        now = time.time()
        if not args.json and now - last_note > 30:
            last_note = now
            if not devs:
                print("  waiting: no device attached (%s elapsed)" % fmt_dur(now - t0),
                      file=sys.stderr)
            else:
                states = ", ".join("%s=%s" % (d["serial"], d["state"]) for d in devs)
                print("  waiting: %s" % states, file=sys.stderr)
        time.sleep(max(1.0, args.interval))


def cmd_doctor(args):
    print("adb      : ", end="")
    sys.stdout.flush()
    print(find_adb())
    devs = list_devices()
    if not devs:
        print("devices  : none - connect a device or boot an emulator")
        return 1
    bad = 0
    for d in devs:
        s = d["serial"]
        if d["state"] != "device":
            print("%-24s %-9s not usable (%s)" % (s, d["state"], d["state"]))
            bad += 1
            continue
        problems = []
        rc, out, _ = sh(s, "mkdir -p %s && echo __OK__" % shell_quote(REG_ROOT), timeout=20)
        if "__OK__" not in out:
            problems.append("/data/local/tmp is not writable")
        rc, out, _ = sh(s, "printf %s aGk= | base64 -d", timeout=12)
        if (out or "").strip() != "hi":
            problems.append("base64 -d is unavailable")
        rc, out, _ = sh(s, "date +%s", timeout=12)
        if not (out or "").strip().isdigit():
            problems.append("no usable clock")
        probe = REG_ROOT + "/.probe." + rid(4)
        rc, out, _ = sh(s, "mkdir %s && echo A; mkdir %s || echo B; rmdir %s; echo __OK__"
                        % (shell_quote(probe), shell_quote(probe), shell_quote(probe)), timeout=20)
        if "A" not in (out or "") or "B" not in (out or ""):
            problems.append("mkdir is not atomic - arbitration would be unsafe")
        rc, out, _ = sh(s, "stat -c %%Y %s 2>/dev/null || echo NO" % shell_quote(REG_ROOT), timeout=12)
        if "NO" in (out or ""):
            problems.append("stat -c %Y unsupported (stale-gate recovery is disabled)")
        if problems:
            bad += 1
            print("%-24s %-9s PROBLEMS" % (s, d["model"] or "?"))
            for p in problems:
                print("    - " + p)
        else:
            print("%-24s %-9s OK" % (s, d["model"] or "?"))
    print("\nregistry : %s" % REG_ROOT)
    print("state    : %s" % LOCAL_STATE)
    return 0 if bad == 0 else 1


def cmd_watch(args):
    try:
        while True:
            if not args.once:
                os.system("cls" if os.name == "nt" else "clear")
            print(datetime.now().strftime("%H:%M:%S")
                  + "  multi-agent-droid-desk  (ctrl-c to stop)")
            print("-" * 96)
            try:
                cmd_list(argparse.Namespace(json=False))
            except SystemExit:
                print("no online device")
            if args.once:
                return 0
            time.sleep(max(0.5, args.interval))
    except KeyboardInterrupt:
        return 0


def cmd_pool_add(args):
    # Fail before writing: a pool that matches nothing, or matches ambiguously,
    # is a typo the user should hear about now rather than at first acquire.
    candidate = {"match": list(args.match)}
    devs, problems = pool_devices(candidate)
    if problems:
        die("cannot define pool %r:\n  %s" % (args.name, "\n  ".join(problems)))
    rec = pool_define(args.name, args.match, args.sticky_default)
    print("POOL %s  %d device%s  (%s)"
          % (args.name, len(devs), "" if len(devs) == 1 else "s",
             ", ".join(d["serial"] for d in devs)))
    if rec.get("sticky_default"):
        print("  sticky by default: agents wait for their own device")
    return 0


def cmd_pool_list(args):
    pools = pools_for_project()
    names = sorted(k for k in pools if not k.startswith("_"))
    if not names:
        print("no pools in this project (%s)" % project_key())
        print("  define one:  desk.py pool add emulator --match 21503")
        return 0
    agent = agent_name()
    for name in names:
        pool = pools[name]
        devs, problems = pool_devices(pool)
        print("%s%s" % (name, "  [sticky]" if pool.get("sticky_default") else ""))
        aff = pool_affinity(agent, name)
        aff_serial = (aff or {}).get("serial")
        for d in devs:
            try:
                held = device_held(d["serial"])
            except Exception:
                held = None
            state = "BUSY" if held else ("FREE" if held is False else "????")
            mark = "  <- your last" if d["serial"] == aff_serial else ""
            print("  %-24s %-5s %s%s" % (d["serial"], state, d["model"] or "?", mark))
        for p in problems:
            print("  ! " + p)
        if not devs and not problems:
            print("  (no matching device online)")
    return 0


def cmd_pool_remove(args):
    if pool_remove(args.name):
        print("removed pool %s" % args.name)
        return 0
    print("no pool named %r in this project" % args.name, file=sys.stderr)
    return 1


def cmd_pool_prune(args):
    """Drop affinity entries that can no longer be used.

    One-shot agents (a CI run, a throwaway session) leave a row behind for every
    pool they touched. Left alone the index grows without bound, and worse, a
    recycled agent id could inherit a stale affinity. Only entries whose serial
    has left the pool, or that are older than --days, are removed.
    """
    removed = 0
    with pools_locked():
        data = read_pools()
        proj = data.get(project_key(), {})
        aff = proj.get("_affinity")
        if isinstance(aff, dict):
            cutoff = ""
            if args.days is not None:
                # --days 0 means "everything": cutoff at now would only match
                # entries stamped in the future, which never happens.
                if args.days <= 0:
                    cutoff = "9999-12-31T23:59:59"
                else:
                    cutoff = time.strftime(
                        "%Y-%m-%dT%H:%M:%S",
                        time.localtime(time.time() - args.days * 86400))
            pool_members = {}
            for pname, pool in proj.items():
                if pname.startswith("_"):
                    continue
                devs, _ = pool_devices(pool)
                pool_members[pname] = {d["serial"] for d in devs} | set(pool.get("match", []))
            for agent in list(aff):
                for pname in list(aff.get(agent) or {}):
                    rec = aff[agent][pname] or {}
                    stale = rec.get("serial") not in pool_members.get(pname, set()) \
                        if pname in pool_members else True
                    expired = bool(cutoff) and (rec.get("at") or "") < cutoff
                    if stale or expired:
                        del aff[agent][pname]
                        removed += 1
                if not aff.get(agent):
                    aff.pop(agent, None)
            write_pools(data)
    print("pruned %d affinity entr%s" % (removed, "y" if removed == 1 else "ies"))
    return 0


def cmd_log(args):
    d = pick_device(args)
    raw = dev_read(d["serial"], paths(d["serial"])["events"])
    recs = _json_lines(raw)
    if args.tail:
        recs = recs[-args.tail:]
    if args.json:
        print(json.dumps(recs, ensure_ascii=False))
        return 0
    for r in recs:
        ts = datetime.fromtimestamp(int(r.get("at", 0))).strftime("%m-%d %H:%M:%S")
        extra = ""
        if r.get("reason"):
            extra = "  (%s)" % r["reason"]
        print("%s  %-9s %-22s %-11s %s%s"
              % (ts, r.get("event"), r.get("agent", "-"), r.get("mode", "-"),
                 _short(r.get("task", ""), 40), extra))
    return 0


# --------------------------------------------------------------- cli

EPILOG = """\
typical multi-agent pattern
  # 1. see what is going on
  desk.py list

  # 2. background work (install, pull, logcat). Many can run at once.
  desk.py acquire --device pixel --mode background --task "install debug apk" --eta 120

  # 3. a UI walkthrough that must own the screen
  desk.py acquire --device pixel --mode interactive --task "tap through checkout" --eta 300

  # 4. wrap any command so it can never leak the lease
  desk.py run --device pixel --mode analysis --task "frida trace" --eta 600 -- adb shell ps

  # 5. rescue a wedged device
  desk.py status --device pixel
  desk.py steal  --device pixel --force --task "recover"
"""


def build_parser():
    p = argparse.ArgumentParser(prog="desk.py",
                                description="Multi-agent arbitration for shared Android devices.",
                                epilog=EPILOG,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")

    def dev(sp, required_hint=True):
        sp.add_argument("--device", "-d", metavar="HINT",
                        help="serial, serial prefix, model, or substring; "
                             "defaults to ANDROID_SERIAL or the only device")
        sp.add_argument("--json", action="store_true", help="machine-readable output")
        return sp

    def online(sp):
        sp.add_argument("--online-wait", type=float, default=0.0, metavar="SEC",
                        help="if the device is not attached yet, wait up to SEC for it "
                             "(covers unplug/replug; exits 7 on timeout)")
        return sp

    s = sub.add_parser("env", help="adb path, agent id, registry, devices")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_env)

    s = sub.add_parser("list", help="every device: who holds it, ETA, queue")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    s = dev(sub.add_parser("status", help="full detail for one device"))
    online(s)
    s.set_defaults(func=cmd_status)

    s = dev(sub.add_parser("acquire", help="take the device; queues and polls if busy"))
    online(s)
    s.add_argument("--mode", default="interactive", choices=sorted(MODES))
    s.add_argument("--task", required=True, help="what you are doing (shown to other agents)")
    s.add_argument("--eta", type=int, default=300, metavar="SEC",
                   help="max seconds you expect to need; used for recovery and queue estimates")
    s.add_argument("--priority", type=int, help="override the mode default; higher wins")
    s.add_argument("--wait", type=int, metavar="SEC",
                   help="max seconds to wait in queue (default %d; 0 = fail fast)" % DEFAULT_WAIT)
    s.add_argument("--ttl", type=int, default=DEFAULT_TTL, help="heartbeat expiry in seconds")
    s.add_argument("--agent", help="agent id (default: host session, else user-dir)")
    s.add_argument("--note", help="free-form context for other agents")
    s.add_argument("--pool", metavar="NAME",
                   help="take any free device from this pool instead of naming one; "
                        "queues across the whole pool when every member is taken")
    s.add_argument("--sticky", action="store_true",
                   help="with --pool: wait for the device this agent used last instead of "
                        "moving to another free member (default is availability first)")
    s.set_defaults(func=cmd_acquire)

    s = dev(sub.add_parser("heartbeat", help="prove you are alive; refreshes the hard deadline"))
    online(s)
    s.add_argument("--lease", help="lease id (recommended; detects takeover)")
    s.add_argument("--extend", type=int, default=0, metavar="SEC", help="extend the declared ETA")
    s.add_argument("--agent", help="agent id fallback when --lease is omitted")
    s.set_defaults(func=cmd_heartbeat)

    s = dev(sub.add_parser("release", help="give the device back"))
    online(s)
    s.add_argument("--lease", help="release this lease id (strict)")
    s.add_argument("--agent", help="release leases owned by this agent")
    s.add_argument("--any", action="store_true", help="release every holder on the device")
    s.add_argument("--outcome", default="ok", choices=["ok", "fail", "abort"])
    s.add_argument("--note")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_release)

    s = dev(sub.add_parser("steal", help="take over from a wedged holder"))
    online(s)
    s.add_argument("--mode", default="interactive", choices=sorted(MODES))
    s.add_argument("--task", required=True)
    s.add_argument("--eta", type=int, default=300)
    s.add_argument("--priority", type=int)
    s.add_argument("--ttl", type=int, default=DEFAULT_TTL)
    s.add_argument("--agent")
    s.add_argument("--note")
    s.add_argument("--force", action="store_true", help="required when the device is held")
    s.set_defaults(func=cmd_steal)

    s = dev(sub.add_parser("cancel", help="leave the queue without ever holding"))
    online(s)
    s.add_argument("--lease", help="queue lease id")
    s.add_argument("--agent")
    s.set_defaults(func=cmd_cancel)

    s = dev(sub.add_parser("run", help="acquire, run a host command, release automatically"))
    online(s)
    # run wraps someone else's command, so it cannot promise one tidy line. In
    # json mode stdout is reserved for a single summary object printed after the
    # work finishes; the wrapped command's stdout moves to stderr.
    for a in s._actions:
        if a.dest == "json":
            a.help = "stdout is one summary object after the work finishes (inner output goes to stderr)"
    s.add_argument("--mode", default="background", choices=sorted(MODES))
    s.add_argument("--task", required=True)
    s.add_argument("--eta", type=int, default=300)
    s.add_argument("--priority", type=int)
    s.add_argument("--wait", type=int)
    s.add_argument("--ttl", type=int, default=DEFAULT_TTL)
    s.add_argument("--agent")
    s.add_argument("--note")
    s.add_argument("command", nargs=argparse.REMAINDER)
    s.set_defaults(func=cmd_run)
    s = dev(sub.add_parser("gc", help="drop abandoned waiters and old logs"))
    online(s)
    s.set_defaults(func=cmd_gc)

    s = dev(sub.add_parser(
        "maintain",
        help="reboot/shutdown/etc: close the door, drain every holder, then act"))
    s.add_argument("--kind", choices=sorted(MAINTENANCE_KINDS),
                   help="what you are about to do: " +
                        "; ".join("%s=%s" % (k, v) for k, v in sorted(MAINTENANCE_KINDS.items())) +
                        " (required unless --cancel)")
    s.add_argument("--reason", help="why (shown to every agent that gets refused)")
    s.add_argument("--wait", type=int, default=180, metavar="SEC",
                   help="how long to wait for holders to finish (default 180)")
    s.add_argument("--eta", type=int, default=180, metavar="SEC",
                   help="how long you expect the maintenance itself to take")
    s.add_argument("--ttl", type=int, default=900,
                   help="barrier heartbeat expiry; guards against you dying mid-drain")
    s.add_argument("--force", action="store_true",
                   help="interrupt holders instead of waiting for them")
    s.add_argument("--hold", action="store_true",
                   help="drain and keep the door closed; run the action yourself")
    s.add_argument("--cancel", action="store_true", help="clear a barrier")
    s.add_argument("--lease", help="with --cancel, only clear this barrier")
    s.add_argument("--dry-run", action="store_true", help="drain, then only print the command")
    s.add_argument("--boot-mode", help="extra reboot arg, e.g. bootloader / recovery")
    s.add_argument("--command", help="shell command for --kind custom")
    s.add_argument("--timeout", type=int, default=60, help="adb timeout for the action")
    s.add_argument("--agent")
    s.set_defaults(func=cmd_maintain)

    s = dev(sub.add_parser("maintenance", help="is a device closed for maintenance?"))
    s.set_defaults(func=cmd_maintenance_status)

    s = sub.add_parser("wait-online",
                       help="block until the device is back (survives unplug/reboot)")
    s.add_argument("--device", "-d", metavar="HINT",
                   help="which device to wait for; defaults to ANDROID_SERIAL or the only one")
    s.add_argument("--timeout", type=int, default=600, metavar="SEC",
                   help="give up after SEC seconds (default 600; 0 = forever)")
    s.add_argument("--interval", type=float, default=2.0, help="poll interval")
    s.add_argument("--ready", action="store_true",
                   help="also wait for sys.boot_completed=1, not just an adb connection")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_wait_online)

    s = sub.add_parser("doctor", help="verify a device can host the registry")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("watch", help="live dashboard")
    s.add_argument("--interval", type=float, default=2.0)
    s.add_argument("--once", action="store_true")
    s.set_defaults(func=cmd_watch)

    s = dev(sub.add_parser("log", help="event history for a device"))
    online(s)
    s.add_argument("--tail", type=int, default=0, help="only the last N events")
    s.set_defaults(func=cmd_log)

    s = sub.add_parser("pool", help="define and inspect device pools (any-of groups)")
    psub = s.add_subparsers(dest="pool_cmd", required=True)

    a = psub.add_parser("add", help="define or replace a pool in this project")
    a.add_argument("name")
    a.add_argument("--match", action="append", required=True, metavar="HINT",
                   help="serial, serial prefix, model or substring; repeat for several devices")
    a.add_argument("--sticky-default", action="store_true",
                   help="agents always wait for their own device unless --sticky is off")
    a.set_defaults(func=cmd_pool_add)

    a = psub.add_parser("list", help="pools in this project, members and occupancy")
    a.set_defaults(func=cmd_pool_list)

    a = psub.add_parser("remove", help="drop a pool definition")
    a.add_argument("name")
    a.set_defaults(func=cmd_pool_remove)

    a = psub.add_parser("prune", help="drop stale affinity entries from the index")
    a.add_argument("--days", type=int, metavar="N",
                   help="also drop entries not used in N days")
    a.set_defaults(func=cmd_pool_prune)

    return p


def main(argv=None):
    p = build_parser()
    args = p.parse_args(argv)
    if not getattr(args, "func", None):
        p.print_help()
        return 2
    try:
        return args.func(args) or 0
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
