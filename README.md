# Multi-Agent Android Desk

<img src="assets/multi-agent-droid-desk-icon-512.png" width="96" alt="Multi-Agent Android Desk icon">

An AI-agent skill that arbitrates Android devices among several agents working over `adb` — a
desk per device, an occupancy per turn.

[中文](README.zh-CN.md) | **English**

## The problem

Two agents, one phone. While agent A taps through a checkout flow, agent B runs `adb install`
behind its back, and A's screenshot comes back of the wrong screen. Or a tracer dies holding the
device and nothing can use it again until someone unplugs it.

`adb` has no notion of ownership. Every agent sees the same device list and assumes it is alone.

## What it does

This skill puts a **lease registry on the device itself** — `/data/local/tmp/.multi-agent-droid-desk`
— so every agent on every host that can `adb` into it sees the same truth. No daemon, no database,
no host-side lock files to drift apart.

| Guarantee | How |
|---|---|
| **Mutual exclusion** | `mkdir` on the device is an atomic create-if-not-exists; exactly one caller wins |
| **No preemption while you hold it** | a live lease is never revoked by peers; only an explicit `steal --force` or `maintain --force` interrupts, and both are recorded as events |
| **Crash self-healing** | heartbeat + TTL (150s default); a dead agent's lease is reclaimed automatically |
| **Fair queueing** | waiters register a priority and poll with backoff; exclusive beats concurrent, FIFO within a priority |
| **Survives unplug and reboot** | the registry is on disk on the device; barriers self-clear via `boot_id` |
| **Session-destroying ops are gated** | `maintain` closes the door *first*, then drains, then reboots — never the reverse |
| **Cheap to call** | one command, one short line, exit codes instead of text parsing |

```console
$ desk.py list
127.0.0.1:21503          INTERACTIVE garen-5180          hb:2s   eta 5m      tap through checkout
emulator-5554            FREE      available

$ desk.py list
127.0.0.1:21503          SHARED    2 concurrent
    garen-21264 | background | install debug apk
    garen-25804 | shared     | read build props
```

**Take a lease even when you are alone.** "One agent, one device" is not an exemption — it is the
common case, and exactly where you drift back to between parallel bursts. You cannot know from
where you sit whether a second agent is about to start on this device, and a lease you skipped is a
lease that cannot block anyone. One short line per command is cheap; a run that succeeds against
someone else's half-finished install and reports a confident wrong answer is not. Skip this only
for work that never touches a device: gradle, git, editing source.

## Install

### One-click install for AI agents

Copy the block below and paste it to your agent. It is agent-agnostic — it only asks the agent to
clone, copy, and confirm:

> Please install the Multi-Agent Android Desk skill for me: clone the repository
> https://github.com/Jayvinz/multi-agent-droid-desk and copy the `skills/multi-agent-droid-desk/`
> folder into the directory where this agent loads user-level `SKILL.md`-format skills (create
> parent directories if missing). When done, confirm that SKILL.md exists at the installed path and
> report the path back to me.

### Manual install

The repo root is **not** the skill directory — the skill lives in `skills/multi-agent-droid-desk/`,
because the repo also carries a README, changelog, build script and license. Clone, then link the
skill directory into your skills folder:

```bash
git clone https://github.com/Jayvinz/multi-agent-droid-desk ~/src/multi-agent-droid-desk
ln -s ~/src/multi-agent-droid-desk/skills/multi-agent-droid-desk \
      ~/.workbuddy/skills/multi-agent-droid-desk
```

On Windows without symlink privileges, copy the directory instead:

```bash
git clone https://github.com/Jayvinz/multi-agent-droid-desk "$HOME/src/multi-agent-droid-desk"
cp -r "$HOME/src/multi-agent-droid-desk/skills/multi-agent-droid-desk" \
      "$HOME/.workbuddy/skills/multi-agent-droid-desk"
```

Installing must leave `SKILL.md` exactly one level deep —
`~/.workbuddy/skills/multi-agent-droid-desk/SKILL.md`. Copying the whole repo instead of the skill
subdirectory leaves it two levels deep, and the skill will not be discovered.

Only the skill package is installed; `scripts/` and the other repo scaffolding stay in the clone.

### GUI install (WorkBuddy)

If you use WorkBuddy, the marketplace can do the clone-and-link step for you. Three clicks:

<img src="assets/workbuddy-skill-install.png" width="720" alt="Installing the skill from the WorkBuddy Skills tab: open Experts / Skills / Connectors, click Skills, search for the name, then click + on the card">

1. Click **专家·技能·连接器** (Experts · Skills · Connectors) in the left sidebar, then the **技能**
   (Skills) tab at the top.
2. Type **Multi-Agent Android Desk** into the search box.
3. Click the **`+`** button on the right of the card.

Two things about that screen are easy to misread:

- The **推荐** (Recommended) tab is selected by default and shows `0` — the installed listing lives
  under the **SkillHub** tab next to it, which is where the `1` is. Switch tabs before concluding
  the skill is missing.
- The `+` sits inside the card, on the right edge. The card title is not a button.

The `2 次下载 / 0 人收藏` line is marketplace telemetry, not a health signal — a recently published
skill shows a low count no matter how well it works.

After installing, run the verification below. The GUI path puts files in the same place as the
manual one (the SKILL.md one level deep), so `doctor` works identically either way.

### Requirements

`adb` on `PATH` (or `ANDROID_HOME` / `ANDROID_SDK_ROOT` set) and Python 3.8+. No third-party
packages — the implementation is stdlib only.

### Verify the install

Check that the host and every attached device can host the registry. `doctor` takes no device
argument; it checks them all:

```bash
python ~/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py doctor
```

Then ask your agent:

> Who is holding device 21503 right now, and what is queued behind it?

If the skill is wired up, the agent reaches for `desk.py list` before touching the device. If it
goes straight to `adb`, the skill is not being picked up — check that `SKILL.md` sits one level
deep in the skills directory.

## Quick start

```bash
DROID=~/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py   # script path; occupancy ids are the --lease values

python "$DROID" list                                             # who holds what
python "$DROID" acquire -d 21503 --mode interactive \
    --task "tap through checkout" --eta 300                      # take it
python "$DROID" heartbeat -d 21503 --lease 163457-r4tqf          # keep it alive
python "$DROID" release   -d 21503 --lease 163457-r4tqf --outcome ok
```

Or bracket a command so the occupancy can never leak:

```bash
python "$DROID" run -d 21503 --mode analysis --task "trace cold start" --eta 600 -- \
    adb -s 21503 logcat -d -t 200 > logcat.txt
```

## Usage

### Modes

| Mode | Class | Default priority | Use for |
|---|---|---|---|
| `interactive` | exclusive | 80 | tapping, swiping, typing, judging screenshots |
| `analysis` | exclusive | 60 | frida/objection, debugger, logcat loops, reverse engineering |
| `exclusive` | exclusive | 60 | your own anything-that-owns-the-device work |
| `background` | concurrent | 30 | install, push, pull, clear data, settings |
| `shared` | concurrent | 20 | read one property or screenshot |

Exclusive blocks everything. Concurrent holders run in parallel but yield to exclusive work. That
is what stops an install from corrupting a UI walkthrough without serialising every background job
behind every other one.

`--eta` is your honest estimate, not a deadline: it drives queue estimates and shows as `OVERDUE`
when you overrun, so peers can decide to interrupt you. What actually revokes a lease is a dead
heartbeat (TTL), not an overrun estimate. Long task? `heartbeat --extend 180` instead of dying.

### Device pools

Naming a device is right when the device matters. When it doesn't — "run the UI suite on some
phone" — a pool takes whichever is free and queues only when every member is busy.

```bash
python "$DROID" pool add lab --match 21503 --match d7b5cbfe   # once per project
python "$DROID" acquire --pool lab --mode interactive --task "checkout flow"
python "$DROID" pool list                                     # members and occupancy
```

Selection order:

1. **This agent's last device, if free** — the pool remembers affinity per agent, so a follow-up
   task lands where the environment is already prepared
2. **Any free member**, least recently used first — availability beats affinity
3. **All taken** — queue across the whole pool, take whichever frees up first

`--sticky` waits for the agent's own device instead of moving (set `--sticky-default` on the pool
to make that the rule). A `--match` that hits more than one device is rejected rather than silently
expanded: handing out a device the caller never included is what produces wrong test results.

Pools are scoped to the working directory and stored on the host, so they are single-host by
design — two machines keep two indexes. Per-device exclusion is unaffected; the device-side `mkdir`
lock still guarantees no device has two exclusive holders.

### Exit codes

| Code | Meaning | What to do |
|---|---|---|
| `0` | held | proceed |
| `4` | busy / timeout | do host-side work, retry with a larger `--wait` |
| `5` | your occupancy is gone | stop touching the device, re-acquire |
| `6` | maintenance in progress | wait, or ask who is rebooting |
| `7` | device offline | `wait-online`, then retry the **same** id |

**Exit 7 is not exit 5.** `7` means unreachable — your occupancy is probably still yours. Treating
it as `5` abandons a lease you still hold, blocking the device until the TTL expires.

### Reboot and shutdown

A reboot destroys every agent's session, so it gets its own primitive:

```bash
python "$DROID" maintain -d 21503 --kind reboot --reason "kernel params" --wait 180
```

It closes the door first (new acquires get exit 6), asks holders to wrap up, and only acts once
they have drained. If they do not drain within `--wait`, **nothing happens** and the door reopens
(exit 4) — a cancelled reboot is cheap, a reboot under a running tracer is not. `--force`
interrupts holders; use it only for a wedged agent.

`--hold` drains and leaves the door closed so you can perform the operation yourself, then
`maintain --cancel --lease <id>` to reopen. Other kinds: `shutdown`, `recovery`, `bootloader`,
`remount`, `wipe`, `custom` (with `--command`).

### Recovering a wedged device

```bash
python "$DROID" list                    # FREE / STALE / <mode> / SHARED / CLOSED
python "$DROID" status -d 21503         # --json gives {owner,readers,queue,maintenance}
```

`STALE` means the holder stopped heartbeating and the next `acquire` reclaims it automatically — no
action needed. `steal --force` is for a holder that is **alive but stuck**; it interrupts them and
is logged. Never edit files under the registry by hand: use `release` / `steal` / `gc` /
`maintain --cancel`.

## How it works

### Two storage locations, one for each kind of truth

The registry that decides *who holds what right now* lives **on the device**, so hosts cannot
disagree about it. The host-side index — pool definitions and per-agent affinity — is ordinary
per-user application state, in the platform's own location:

| Platform | Path |
|---|---|
| Windows | `%LOCALAPPDATA%\multi-agent-droid-desk` |
| Linux / macOS | `$XDG_STATE_HOME/multi-agent-droid-desk` (default `~/.local/state/...`) |

It is deliberately **not** inside any one agent's config tree, because the index is meant to be
shared by several agents that may come from different vendors. `MULTI_AGENT_DROID_DESK_STATE`
overrides it when several hosts should point at one index. `desk.py env` prints both paths and
where the state path came from.

### Agent identity

An agent needs a stable id, or the registry cannot tell "same agent, next call" from "someone
else". Resolution order: `LEASE_AGENT` (explicit) → the host's session id (stable for the life of
the session) → `cwd` + user. Set `LEASE_AGENT` in CI to something identifying — `ci-$CI_JOB_ID`,
or `feat-login/$(git branch --show-current)` in a multi-worktree repo — so humans reading `list`
know who to talk to.

### Command reference

17 subcommands. `desk.py --help` lists them; `desk.py <cmd> --help` documents each.

| Command | Purpose |
|---|---|
| `env` | adb path, agent id, registry and state paths, devices |
| `list` / `status` | occupancy and queue, for all devices or one |
| `acquire` / `release` | take or return a device (by name or `--pool`) |
| `run` | acquire → run a host command → release, leak-proof |
| `heartbeat` | prove you are alive; `--extend` to raise the deadline |
| `steal` / `cancel` | take over from a wedged holder / leave the queue |
| `wait-online` | block until a device comes back, survives unplug and reboot |
| `maintain` / `maintenance` | close the door, drain, then reboot / inspect a barrier |
| `pool add\|list\|remove\|prune` | define and inspect any-of device groups |
| `gc` / `log` / `watch` / `doctor` | housekeeping, event history, live dashboard, diagnostics |

`run --json` prints exactly one summary object on stdout after the work finishes
(`{ok, lease, device, held_sec, outcome, rc}`); the wrapped command's output goes to stderr so a
parser never sees it. That `rc` also disambiguates "could not acquire" from "the command exited 4",
which are otherwise both `4`.

More recipes — heartbeat loops, multi-device fan-out, CI, troubleshooting decision tables — are in
[`references/patterns.md`](skills/multi-agent-droid-desk/references/patterns.md), which the skill
loads on demand.

## Development

```bash
python -m py_compile skills/multi-agent-droid-desk/scripts/desk.py
python skills/multi-agent-droid-desk/scripts/desk.py doctor
```

`scripts/build_skillhub.py` is the single build entry point, used identically on your machine and
in CI:

```bash
python scripts/build_skillhub.py --check-only    # validate only
python scripts/build_skillhub.py                 # validate + write dist/multi-agent-droid-desk.zip
python scripts/build_skillhub.py --tag v1.6.0    # also enforce tag == version
```

It refuses to build when the package would be rejected or would behave badly on upload:

| Check | Why it matters |
|---|---|
| `display_name`, `description_zh`, `description_en`, `author` present | without them the listing falls back to the Latin slug and shows no localized blurb |
| `description` is one line | SkillHub reads the frontmatter line by line; a folded block (`>-`) is stored as the literal string `>-` |
| no `: ` in `description` | breaks strict YAML parsers even though the platform tolerates it |
| `agent_created: true` present | without it `skill_manage` cannot edit the skill later |
| versions agree | `SKILL.md`, `_skillhub_meta.json` and the git tag must match |
| `source` is not `marketplace` | the app **deletes** installed dirs whose meta claims `marketplace` but lacks `installedAt` |
| icon is square PNG, 256–2048 px | a small icon looks broken in the listing |
| every bundled path in `SKILL.md` ships | dangling references break the agent at runtime |
| `scripts/*.py` compiles | a syntax error ships silently otherwise |

Then it re-opens the zip and verifies it the way the platform does — `SKILL.md` at a discoverable
depth, a single top-level directory, no build noise, frontmatter intact — and prints the SHA-256.
Builds are reproducible: the same commit produces a byte-identical zip.

### Cutting a release

```bash
git tag v1.6.0
git push origin v1.6.0
```

CI validates, builds, asserts reproducibility, smoke-tests `desk.py` from inside the zip, and
attaches `multi-agent-droid-desk.zip` plus a `.sha256` to a GitHub Release. Download that zip and
upload it in the SkillHub console as-is — **do not unzip it first, and do not re-zip the extracted
folder**, or the required `multi-agent-droid-desk/SKILL.md` root layout is lost.

See [CHANGELOG.md](CHANGELOG.md) for the version history and the reasoning behind naming and
terminology decisions.

## Repository layout

```
multi-agent-droid-desk/
├── README.md                        # this file
├── README.zh-CN.md                  # Chinese README
├── CHANGELOG.md
├── LICENSE                          # MIT
├── skills.sh.json                   # skills.sh grouping metadata
├── assets/
│   └── multi-agent-droid-desk-icon-512.png   # the icon both READMEs show
├── dist/                            # build output (gitignored)
├── scripts/
│   ├── build_skillhub.py            # validate + build the uploadable zip
│   └── rebuild_skill_cache.py       # regenerate the host skill-list cache
├── .github/workflows/build.yml      # CI: validate on PR, build on main, release on tag
└── skills/
    └── multi-agent-droid-desk/      # the skill package — this is what gets published
        ├── SKILL.md                 # frontmatter + agent-facing instructions
        ├── _skillhub_meta.json      # marketplace metadata (localized descriptions, examples, tags)
        ├── assets/icon.png          # 512x512 listing icon
        ├── references/patterns.md   # heartbeat loops, fan-out, CI, troubleshooting
        └── scripts/desk.py          # the implementation, stdlib only
```

A repo carries one skill package under `skills/<name>/`, matching the `skills/` convention used by
the other skills published from this account. The folder name must equal the `name` in the
frontmatter, because the host locates a skill by its directory.

`skills/multi-agent-droid-desk/` is the installable unit; everything outside it is repo scaffolding.
Only that folder goes into the zip, and its name is the first level inside the archive.

## License

MIT — see [LICENSE](LICENSE).
