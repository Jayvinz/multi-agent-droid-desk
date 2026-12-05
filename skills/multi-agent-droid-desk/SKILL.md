---
name: multi-agent-droid-desk
display_name: Multi-Agent Android Desk
description: Coordinate multiple agents that share Android devices over adb, using a lease registry kept on the device itself, and assign devices from a pool when any of several will do - take a free one, keep the same device for the same agent across tasks, and queue only when every member is taken. Use before touching a device at all, including adb install/push/pull, logcat or dumpsys loops, screencap, UI automation, appium, uiautomator, frida tracing, force-stop, settings and permission changes, plus reboot, shutdown, remount, and wipe. Take the lease even when only one agent is working - a skipped lease blocks nobody, and one costs a single short line. Trigger on 设备被占用, 排队用设备, 独占设备, 谁在用这台设备, 哪台设备空着, 分配一台设备, 指定设备, 重启设备, device lease, device pool, which device is free. Skip only for host-only work such as gradle, git, or editing source.
description_zh: 开发期多个 agent 共用 Android 设备时的秩序层：设备端登记簿、排他占用、心跳保活、按池分配与跨池排队、崩溃自动回收、重启前的全局闸门。占用一台、排队等空闲、保留同一台给同一个 agent，都在一次命令里。
description_en: Ordering layer for several agents sharing Android devices during development - on-device registry, exclusive occupancy, heartbeat keepalive, pool-based assignment with cross-pool queueing, crash reclaim, and a maintenance barrier before reboots.
version: 1.6.0
author: "Jayvinz"
license: MIT
tags:
  - android
  - adb
  - multi-agent
  - device-management
  - concurrency
agent_created: true
---

# Multi-Agent Android Desk

Think of each Android device as a **desk** — one seat, first come first served. Several agents
share those desks. Without arbitration: half-installed APKs, screenshots of the wrong screen,
a tracer that kills the app under test, or a device claimed forever by a dead agent. The
registry lives **on the device** (`/data/local/tmp/.multi-agent-droid-desk`), so every agent that can
adb in sees the same truth. Mutual exclusion is `mkdir` (atomic create-if-new).

**What the name means.** Every part is load-bearing: **multi-agent** = several agents contending,
which is the whole reason this exists (not one agent needing a helper for its own phone);
**Android** = the devices being shared, stated plainly so the skill is findable by what it manages;
**desk** = the shared seat an agent occupies. A *lease* is only the mechanism — the receipt that
says you are sitting at that desk right now.

The package slug stays `multi-agent-droid-desk`, and so do the registry path, the state directory
and `MULTI_AGENT_DROID_DESK_STATE`. Those are identifiers other machines and running leases already
refer to; renaming them would strand existing installs for no gain. "Droid" is still Android, it
just is not in the display name anymore.

**Two storage locations, one for each kind of truth.** The registry that decides *who holds what
right now* lives on the device, so hosts cannot disagree about it. The host-side index —
pool definitions and per-agent affinity — is per-user application state in the platform's own
location (`%LOCALAPPDATA%\multi-agent-droid-desk` on Windows, `$XDG_STATE_HOME/multi-agent-droid-desk`
elsewhere), never inside one agent's config tree. `MULTI_AGENT_DROID_DESK_STATE` overrides it
when several hosts should share one index. `desk.py env` prints both paths and where the state
path came from.

**Take the lease even when you are alone.** "One agent, one device" is not an exemption — it is
the common case, and it is exactly the state you drift back into between parallel bursts. You
cannot know from where you sit whether a second agent is about to start on this device, and a
lease you skipped is a lease that cannot block anyone. The per-command cost is one short line;
the cost of the alternative is a run that succeeds against someone else's half-finished install
and reports a confident wrong answer. Cheap insurance beats a wrong conclusion.

Only skip this for work that never touches a device: gradle, git, editing source.

**Token discipline.** Every command prints one short line. Do not re-run `status` "to be sure",
do not loop `list`, and trust exit codes instead of parsing text. The exception is `run`, which
also echoes the wrapped command's own output.

`DROID` below is the script path, nothing else — an occupancy id is always `--lease <id>`:

```bash
DROID="${MULTI_AGENT_DROID_DESK:-$HOME/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py}"
```

## Take a lease when you touch the device

| about to | mode | blocks |
|---|---|---|
| tap, swipe, type, screenshot-to-judge, verify UI, walk through a flow | `interactive` | everyone |
| logcat/dumpsys loop, frida/objection trace, debugger, reverse engineering | `analysis` | everyone |
| install/uninstall/push/pull, clear data, settings, permissions | `background` | only exclusive work |
| read one property/file/screenshot | `shared` | only exclusive work |

Skip only for host-only work or an image the user already gave you.
**Reverse engineering is always `analysis`** — a background install on top of your trace
invalidates it.

```bash
python "$DROID" acquire --device 21503 --mode interactive --task "tap through checkout" --eta 300
```

- `--task` is shown to other agents; make it useful ("checkout, needs screen untouched").
- `--eta` is your **honest estimate** of how long you need. It drives queue estimates and
  shows as `OVERDUE` when you overrun, so peers can decide to interrupt you. It is **not** an
  execution deadline: keep heartbeating and you keep the device. What revokes a lease is a dead
  heartbeat (TTL), not an overrun estimate.
- `--wait 0` fails fast (exit 4) — right when you have other work to do.
- `--priority` overrides the mode default (interactive 80, analysis/exclusive 60,
  background 30, shared 20). Raise it deliberately.

Exit codes: `0` held, `4` busy/timeout, `5` your lease was taken, `6` maintenance,
`7` device offline. Output: `OK <lease> <mode> excl|conc eta=<n>` — save the lease id.

## Many devices, any of them will do

Naming a device every time is right when the device matters — but for "run the UI suite on
some phone", the pool is the whole point: take whichever is free, and only queue when every
one is taken.

```bash
python "$DROID" pool add lab --match 21503 --match d7b5cbfe   # once per project
python "$DROID" pool add emu --match emulator                 # or by model

python "$DROID" acquire --pool lab --mode interactive --task "checkout flow" --eta 300
python "$DROID" pool list                                     # members, occupancy, your last
```

Behaviour, in order:

1. **Your own device, if free.** The pool remembers which member each agent used last, so a
   second task lands on the same device instead of re-provisioning a different one.
2. **Any free member**, least recently used first. Availability beats affinity: being moved
   costs time, being blocked costs more.
3. **All taken → queue across the pool.** Not a per-device queue: a waiter takes whichever
   member frees up first, and wakes within a few seconds.

`--sticky` inverts step 2 — wait for your own device rather than be moved. Use it when the
device holds state you need (an installed test build, a logged-in account). A pool can set
`--sticky-default` to make that the rule.

Pools are per project (keyed by working directory) and stored on the host, not on a device,
because "which of these devices" is a question no single device can answer. That makes them
single-host: two machines keep two indexes. Device-level exclusion is unaffected — the
per-device `mkdir` lock still stops two agents ever holding the same device.

Pool members must match exactly one device each. A sloppy `--match` that hits two is rejected
rather than silently expanded, because handing out a device the caller never meant to include
is the failure mode that produces wrong test results.

## Devices come and go

Do **not** build your own reconnect loop. One flag handles it, and every device-taking
command accepts it:

```bash
python "$DROID" acquire --device 21503 --mode interactive --task "verify login" \
  --eta 240 --online-wait 120
python "$DROID" wait-online --device 21503 --ready --timeout 300
```

| what happened | response |
|---|---|
| **new device plugged in** | nothing. Leases are per-device; the new one starts FREE. Use the right `--device` |
| **brief unplug / jitter / sleep** | **nothing.** The lease lives on the device and is still yours |
| **gone for minutes** | `--online-wait`. The registry is on the device, so nothing is lost while it is away |

`--ready` waits for `sys.boot_completed=1`, not just an adb connection. Use it after a reboot:
adb answers while the framework is still coming up, and installs fail confusingly in that window.

**Two mistakes that cost real time:**

- **Exit 7 is not exit 5.** `7` = unreachable, your lease is probably intact: wait, then retry
  the **same lease id** (do not release, do not re-acquire). `5` = the lease is actually gone.
  Treating 7 as 5 makes you abandon a lease you still hold, blocking the device until the TTL.
- **Never omit `--device` in a script.** It works only while exactly one device is attached;
  plug in a second and the same command starts failing. Also do not poll `list` while waiting —
  it exits 7 when nothing is attached, so the loop becomes a wall of errors.

## User picks the device

A device the user names beats every default, including `ANDROID_SERIAL`. Pass their words
straight through; serial, prefix, model, and substring all work.

| user says | value |
|---|---|
| "21503 那台" | `--device 21503` |
| "在 Pixel 上" | `--device Pixel` |
| "第二台" | run `list`, show serials, ask |
| nothing, one device | omit `--device` (fine interactively, unsafe in scripts) |
| nothing, several devices | **stop and ask** — never guess |

Switching devices mid-task: release with `--outcome abort`, then acquire on the new serial.
Never carry a lease across serials.

## While holding it

A lease lives on heartbeats. Silence longer than the TTL (150s) and peers will reclaim the
device from you.

- **Long task → heartbeat each step** (`heartbeat --lease <id>`). Over ~4 min, run a background
  loop. See `references/patterns.md`.
- **More time → `heartbeat --extend 180`.** Extend instead of dying.
- **`STOP SOON` / `WRAP UP` in a heartbeat = someone is blocked on you.** Finish at the next
  safe point and release. For maintenance it means your session will be destroyed.
- **`LOST` (exit 5) → stop touching the device now.** Your heartbeat lapsed and someone
  reclaimed it, or an agent forced a takeover. A lapsed lease cannot be revived: re-acquire.
- **Running over your `--eta` is allowed** — it shows as `OVERDUE` to peers, who may then ask
  you to stop. Do not game this with a huge eta; nobody trusts a 4-hour estimate and they will
  preempt you.

## Release

```bash
python "$DROID" release --device 21503 --lease <id> --outcome ok
```

Always release, including on failure (`--outcome fail --note "..."`). If you cannot guarantee
that, use `run` instead — it brackets acquire/release around any command:

```bash
python "$DROID" run --device 21503 --mode analysis --task "trace cold start" --eta 600 -- \
  adb -s 21503 shell am start -n com.example/.Main
```

## Reboot, shutdown, and other session-destroying operations

`exclusive` only means "don't touch the screen". A reboot destroys **every** agent's session,
so it needs its own primitive: `maintain`. It **closes the door first**, then drains existing
work, then acts. Waiting first would never finish, because new jobs keep arriving.

```bash
python "$DROID" maintain --device 21503 --kind reboot --reason "kernel params" --wait 180
```

| kind | does |
|---|---|
| `reboot` | restart (add `--boot-mode recovery` or `bootloader`) |
| `shutdown` | power off |
| `recovery` / `bootloader` | reboot into that mode |
| `remount` | system read-write / system state change |
| `wipe` | wipe data |
| `custom` | `--command '<shell>'` |

- New acquires are refused from that moment (exit 6, carrying your `--reason`).
- Holders see `STOP SOON` on their next heartbeat and can finish cleanly.
- If holders do not finish in `--wait`, **nothing changes** and the door reopens (exit 4).
  Prefer this over `--force`.
- `--force` interrupts holders. Only for a wedged agent; say so when you report.
- `--hold` drains and leaves the door closed; you act yourself, then
  `maintain --cancel --lease <id>`.
- Before rebooting anything, **confirm with the user** unless they asked for the reboot.
- After a reboot the barrier self-clears via `boot_id`, so a stale barrier cannot lock the
  device forever.

## Recovering a wedged device

```bash
python "$DROID" list                    # FREE / STALE / <mode> / SHARED / CLOSED
python "$DROID" status --device 21503   # --json gives {owner,readers,queue,maintenance}
```

`STALE` = holder stopped heartbeating; the next acquire reclaims it automatically, no action
needed. `steal --force` is for a holder that is **alive but stuck** — it interrupts them.
Never edit files under the registry by hand; use `release` / `steal` / `gc` / `maintain --cancel`.

## Doing this cheaply

This skill is used many times per session, so its cost compounds. Rules:

- **One command, one line.** Successful calls print a single short line (`OK ...`) — except
  `run`, which wraps your own command and so prints the acquire line, the release line, and one
  stderr line naming what it is about to run. Do not follow up with `status` to confirm — the
  exit code already told you.
- **Never poll `list`.** `acquire --wait N` polls internally and returns when it holds the
  device. A `list` loop burns tokens and can race.
- **Prefer exit codes** (`0`/`4`/`5`/`6`) over parsing text; prefer `--json` over prose.
- **Use `run`** so acquire+release is one call instead of two, and leaks are impossible.
  With `--json`, stdout is exactly one summary object after the work finishes (the wrapped
  command's output moves to stderr), so a parser stays safe.
- **Check once, then act.** `list` at the start of a task; `status` only when something looks
  wrong. Not between every step.
- Heartbeats are cheap (one line) and only needed for tasks over ~4 minutes.

## Failure modes

| symptom | cause | action |
|---|---|---|
| `BUSY` with long ETA | someone working | do host-side work, retry with larger `--wait` |
| `BUSY`, ETA never drops | dead holder | nothing — TTL reclaim handles it |
| `OK` then `LOST` | your heartbeat lapsed or you were stolen | stop, re-acquire, or ask the user |
| exit 6 | maintenance barrier | wait, or ask who is rebooting |
| exit 7 | device unplugged / rebooting | `wait-online`, then retry the **same lease id** |
| `cannot create the registry` | `/data/local/tmp` not writable | run `doctor`; tell the user |
| `doctor`: `mkdir not atomic` | exotic filesystem | do not trust arbitration there |
| worked with 1 device, fails with 2 | you omitted `--device` | always name the device in scripts |

## Files

- `scripts/desk.py` — the whole implementation: stdlib only, Python 3.8+, 17 subcommands
- `references/patterns.md` — heartbeat loops, multi-device fan-out, CI, troubleshooting
- `assets/icon.png` — skill icon for marketplace listing
