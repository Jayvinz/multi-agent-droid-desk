# Multi-Agent Droid Desk

<img src="assets/multi-agent-droid-desk-icon-512.png" width="96" alt="Multi-Agent Droid Desk icon">

An AI-agent skill that arbitrates Android devices among several agents working over `adb` — a
desk per device, an occupancy per turn.

[中文](README.zh-CN.md) | **English**

One machine, two agents, one phone: while agent A taps through a checkout flow, agent B runs
`adb install` behind its back, and the screenshot that comes back is of the wrong screen. Or a
tracer dies holding the device and nobody can use it again without unplugging it.

The name is the scope: **multi-agent** — several agents contending, **droid** — Android
devices, **desk** — the shared seat each one occupies. A *lease* is the receipt that says you
are sitting there right now. In Chinese: **多 Agent 安卓工位**.

## Why this name

The load-bearing word is **agent**. This exists because *more than one* agent competes for the
same devices — not because one agent needs a helper for its own phone. Reading the name, the
intent should be clear before the first line of description: several agents, Android devices,
one shared seat each.

Word order matters, and it is deliberate: subject first (`multi-agent`), then the vertical
(`droid`), then the metaphor (`desk`). Someone scanning a list of skills sees *who this is for*
before *what hardware it touches*.

That intent also explains what the name is *not*:

| Not called | Why not |
|---|---|
| `android-device-lease` (the 1.0 name) | Names one mechanism. The skill also owns queueing, crash reclaim, device pools and maintenance gating — leasing is how it works, not what it is for. |
| `android-device-manager` | `Device Manager` is Android Studio's own tool (AVDs, physical devices, cloud devices). Guaranteed confusion. |
| `droid-desk` | Already a 4.9k-star Android-as-Linux-desktop project, plus an 8-star "local Android development companion" that overlaps with this one. |
| `multi-droid-desk` (the intermediate name) | Reads as multi-*device*, which is the wrong axis. Plenty of tools already manage many devices; almost none arbitrate between many agents. |
| `multi-droid-agent-desk` (rejected as well) | Same length as the final name but buries the axis that matters in the middle. If the word order is going to be read, lead with `multi-agent`. |

**The tradeoff, stated plainly.** `multi-agent` is the most crowded prefix in the ecosystem
(~207k repos on GitHub versus ~31k for `droid`), so leading with it costs discoverability in a
raw repository search. That was the argument against this name, and it lost: distinctiveness
here comes from the full three-word string and from what the skill does, not from the first
token. Nobody searching for "multi-agent" finds this; somebody with the problem — several
agents, one set of Android devices — reads the name and knows.

The on-device registry path and the `MULTI_AGENT_DROID_DESK` environment variable still say
`multi-agent-droid-desk`. That is deliberate, not a leftover: they are invisible to users, and
renaming them would strand leases written by an earlier version for no benefit.

**Take the lease even when you are alone.** "One agent, one device" is not an exemption — it is
the common case, and it is exactly where you drift back to between parallel bursts. You cannot
know from where you sit whether a second agent is about to start on this device, and a lease you
skipped is a lease that cannot block anyone. One short line per command is cheap; a run that
succeeds against someone else's half-finished install and reports a confident wrong answer is
not. Skip this only for work that never touches a device: gradle, git, editing source.

This skill puts a **lease registry on the device itself**
(`/data/local/tmp/.multi-agent-droid-desk`), so every agent on every host that can `adb` in sees
the same truth. No daemon, no database, no host-side lock files to drift out of sync.

**Two storage locations, one for each kind of truth.** The registry that decides *who holds what
right now* lives on the device, so hosts cannot disagree about it. The host-side index — pool
definitions and per-agent affinity — is ordinary per-user application state, in the platform's
own location: `%LOCALAPPDATA%\multi-agent-droid-desk` on Windows,
`$XDG_STATE_HOME/multi-agent-droid-desk` (default `~/.local/state/...`) elsewhere. It is
deliberately **not** inside any one agent's config tree, because the index is meant to be shared
by several agents that may come from different vendors. `MULTI_AGENT_DROID_DESK_STATE` overrides
it when several hosts should point at one index; `desk.py env` prints both paths and where the
state path came from.

```
$ python scripts/desk.py list
127.0.0.1:21503          INTERACTIVE garen-5180           hb:2s      eta 5m         tap through checkout
emulator-5554            FREE      available

$ python scripts/desk.py list
127.0.0.1:21503          SHARED    2 concurrent
    garen-21264 | background | install debug apk
    garen-25804 | shared     | read build props
```

## What it guarantees

| Property | How |
|---|---|
| Mutual exclusion | `mkdir` on the device is an atomic create-if-not-exists; exactly one caller wins |
| Crash self-healing | heartbeat + TTL (150s default); a dead agent's lease is reclaimed automatically |
| Fair queueing | waiters register a priority and poll with backoff; exclusive beats concurrent, FIFO within a priority |
| Session-destroying ops are gated | `maintain` closes the door *first*, then drains, then reboots — never the reverse |
| Survives unplug and reboot | registry is on disk on the device; barriers self-clear via `boot_id` |
| Cheap to call | one command, one short line, exit codes instead of text parsing |

## Install

### One-click install for AI agents

Copy the block below and paste it to your agent. It is agent-agnostic — it only asks the agent
to clone, copy, and confirm:

> Please install the multi-agent-droid-desk skill for me: clone the repository
> https://github.com/Jayvinz/multi-agent-droid-desk and copy the `multi-agent-droid-desk/`
> folder into the directory where this agent loads user-level `SKILL.md`-format skills
> (create parent directories if missing). When done, confirm that SKILL.md exists at the
> installed path and report the path back to me.

### GUI install (WorkBuddy)

In WorkBuddy you can install it from the UI instead of copying files:

1. Click **Experts · Skills · Connectors** in the left sidebar, then open the **Skills** tab.
2. Search for **多 Agent 安卓工位** (or **Multi-Agent Droid Desk**).
3. Install the entry, then verify with the check at the end of this section.

### Manual install

The repo root is **not** the skill directory — the skill itself lives in `multi-agent-droid-desk/`,
because the repo also carries a README, changelog and license. Clone, then link the skill
directory into your skills folder:

```bash
git clone https://github.com/Jayvinz/multi-agent-droid-desk ~/src/multi-agent-droid-desk
ln -s ~/src/multi-agent-droid-desk/multi-agent-droid-desk \
      ~/.workbuddy/skills/multi-agent-droid-desk
```

On Windows without symlink privileges, copy the directory instead:

```bash
git clone https://github.com/Jayvinz/multi-agent-droid-desk "$HOME/src/multi-agent-droid-desk"
cp -r "$HOME/src/multi-agent-droid-desk/multi-agent-droid-desk" \
      "$HOME/.workbuddy/skills/multi-agent-droid-desk"
```

Installing must leave `SKILL.md` exactly one level deep —
`~/.workbuddy/skills/multi-agent-droid-desk/SKILL.md`. A nested
`multi-agent-droid-desk/multi-agent-droid-desk/` will not be picked up.

If a device still has a registry from an earlier spelling of the name, remove it by hand —
`adb -s <serial> shell rm -rf /data/local/tmp/.multi-agent-droid-desk`. The skill does not
look for or migrate legacy paths; there is no installed base to protect.

Requires `adb` on `PATH` (or `ANDROID_HOME`/`ANDROID_SDK_ROOT` set) and Python 3.8+.
No third-party packages.

Verify the host and every attached device can host the registry (no device argument — it
checks them all):

```bash
python ~/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py doctor
```

### Verify the install

Ask your agent something like:

> Who is holding device 21503 right now, and what is queued behind it?

If the skill is wired up, the agent reaches for `desk.py list` before touching the device. If it
goes straight to `adb`, the skill is not being picked up — check that `SKILL.md` sits one level
deep in the skills directory.

## Quick start

```bash
DROID=~/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py   # the script; occupancy ids are the --lease values

python "$DROID" list                                            # who holds what
python "$DROID" acquire -d 21503 --mode interactive \
    --task "tap through checkout" --eta 300                     # take it
python "$DROID" heartbeat -d 21503 --lease L-abc123             # keep it alive
python "$DROID" release   -d 21503 --lease L-abc123 --outcome ok
```

Or bracket a command so the lease can never leak:

```bash
python "$DROID" run -d 21503 --mode analysis --task "trace cold start" --eta 600 -- \
    adb -s 21503 logcat -d -t 200 > logcat.txt
```

## Modes

| Mode | Class | Default priority | Use for |
|---|---|---|---|
| `interactive` | exclusive | 80 | tapping, swiping, typing, judging screenshots |
| `analysis` | exclusive | 60 | frida/objection, debugger, logcat loops, reverse engineering |
| `exclusive` | exclusive | 60 | your own anything-that-owns-the-device work |
| `background` | concurrent | 30 | install, push, pull, clear data, settings |
| `shared` | concurrent | 20 | read one property or screenshot |

Exclusive blocks everything. Concurrent holders run in parallel but yield to exclusive work.
That is what stops an install from corrupting a UI walkthrough without serialising every
background job behind every other one.

## Device pools

Naming a device is right when the device matters. When it doesn't — "run the UI suite on some
phone" — a pool takes whichever is free and queues only when every member is busy.

```bash
python scripts/desk.py pool add lab --match 21503 --match d7b5cbfe   # once per project
python scripts/desk.py acquire --pool lab --mode interactive --task "checkout flow"
python scripts/desk.py pool list                                      # members and occupancy
```

Selection order:

1. **This agent's last device, if free** — the pool remembers affinity per agent, so a follow-up
   task lands where the environment is already prepared
2. **Any free member**, least recently used first — availability beats affinity
3. **All taken** — queue across the whole pool, take whichever frees up first

`--sticky` waits for the agent's own device instead of moving (set `--sticky-default` on the
pool to make that the rule). Pools are scoped to the working directory and stored on the host,
so they are single-host by design: two machines keep two indexes. Per-device exclusion is
unchanged — the device-side `mkdir` lock still guarantees no device has two exclusive holders.

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| `0` | held | proceed |
| `4` | busy / timeout | do host-side work, retry with a larger `--wait` |
| `5` | your lease is gone | stop touching the device, re-acquire |
| `6` | maintenance in progress | wait, or ask who is rebooting |
| `7` | device offline | `wait-online`, then retry the **same** lease |

Exit 7 is not exit 5. `7` means unreachable — your lease is probably still yours.

## Reboot and shutdown

A reboot destroys every agent's session, so it gets its own primitive:

```bash
python "$DROID" maintain -d 21503 --kind reboot --reason "kernel params" --wait 180
```

It closes the door first (new acquires get exit 6), asks holders to wrap up, and only acts once
they have drained. If they do not drain in `--wait`, **nothing happens** and the door reopens.
`--force` interrupts them; use it only for a wedged agent.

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
│   └── build_skillhub.py            # validate + build the uploadable zip
├── .github/workflows/build.yml      # CI: validate on PR, build on main, release on tag
└── multi-agent-droid-desk/          # the skill package — this is what gets published
    ├── SKILL.md                     # frontmatter + agent-facing instructions
    ├── _skillhub_meta.json          # marketplace metadata (zh/en descriptions, examples, tags)
    ├── assets/icon.png              # 512x512 listing icon
    ├── references/patterns.md       # heartbeat loops, fan-out, CI, troubleshooting
    └── scripts/desk.py              # the implementation, stdlib only
```

The `multi-agent-droid-desk/` folder is the installable unit; everything outside it is repo
scaffolding. Only that folder goes into the zip, and its name is the first level inside the
archive.

## Publishing

`scripts/build_skillhub.py` is the single build entry point, used identically on your
machine and in CI:

```bash
python scripts/build_skillhub.py --check-only    # validate only
python scripts/build_skillhub.py                 # validate + write dist/multi-agent-droid-desk.zip
python scripts/build_skillhub.py --tag v1.0.0    # also enforce tag == version
```

It refuses to build when the package would be rejected or would behave badly on upload:

| Check | Why it matters |
|---|---|
| `description` is one line | SkillHub reads the frontmatter line by line; a folded block (`>-`) is stored as the literal string `>-` |
| no `: ` in `description` | breaks strict YAML parsers even though the platform tolerates it |
| `agent_created: true` present | without it `skill_manage` cannot edit the skill later |
| versions agree | `SKILL.md`, `_skillhub_meta.json` and the git tag must match |
| `source` is not `marketplace` | the app **deletes** installed dirs whose meta claims `marketplace` but lacks `installedAt` |
| icon is square PNG, 256–2048 px | a small icon looks broken in the listing |
| every bundled path in `SKILL.md` ships | dangling references break the agent at runtime |
| `scripts/*.py` compiles | a syntax error ships silently otherwise |

Then it re-opens the zip and verifies it the way the platform does — `SKILL.md` at a
discoverable depth, a single top-level directory, no build noise, frontmatter intact — and
prints the SHA-256. Builds are reproducible: the same commit produces a byte-identical zip.

### Cutting a release

```bash
git tag v1.0.0
git push origin v1.0.0
```

CI validates, builds, asserts reproducibility, smoke-tests `desk.py` from inside the zip, and
attaches `multi-agent-droid-desk.zip` plus a `.sha256` to a GitHub Release. Download that zip and
upload it in the SkillHub console as-is — **do not unzip it first, and do not re-zip the
extracted folder**, or the required `multi-agent-droid-desk/SKILL.md` root layout is lost.

## Development

```bash
python -m py_compile multi-agent-droid-desk/scripts/desk.py
python multi-agent-droid-desk/scripts/desk.py doctor
```

Build the uploadable zip with `python scripts/build_skillhub.py` — see
[Publishing](#publishing) for what it checks.

## License

MIT — see [LICENSE](multi-agent-droid-desk/LICENSE).
