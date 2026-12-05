# Multi-Droid Desk

[中文](README.zh-CN.md) | **English**

Arbitration for several agents sharing Android devices over `adb` — a desk per device, a lease
per turn.

One machine, two agents, one phone: while agent A taps through a checkout flow, agent B runs
`adb install` behind its back, and the screenshot that comes back is of the wrong screen. Or a
tracer dies holding the device and nobody can use it again without unplugging it.

The name is the scope: **multi** agent, **droid** device, **desk** the shared seat. A *lease* is
the receipt that says you are sitting there right now. In Chinese: **多机工位**.

This skill puts a **lease registry on the device itself**
(`/data/local/tmp/.multi-droid-desk`), so every agent on every host that can `adb` in sees
the same truth. No daemon, no database, no host-side lock files to drift out of sync.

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

The repo root is **not** the skill directory — the skill itself lives in `multi-droid-desk/`,
because the repo also carries a README, changelog and license. Clone, then link the skill
directory into your skills folder:

```bash
git clone https://github.com/Jayvinz/multi-droid-desk ~/src/multi-droid-desk
ln -s ~/src/multi-droid-desk/multi-droid-desk \
      ~/.workbuddy/skills/multi-droid-desk
```

On Windows without symlink privileges, copy the directory instead:

```bash
git clone https://github.com/Jayvinz/multi-droid-desk "$HOME/src/multi-droid-desk"
cp -r "$HOME/src/multi-droid-desk/multi-droid-desk" \
      "$HOME/.workbuddy/skills/multi-droid-desk"
```

Installing must leave `SKILL.md` exactly one level deep —
`~/.workbuddy/skills/multi-droid-desk/SKILL.md`. A nested
`multi-droid-desk/multi-droid-desk/` will not be picked up.

### Upgrading from `android-device-lease` (pre-1.1)

1.1.0 renamed the skill and moved the on-device registry from
`/data/local/tmp/.android-agent-lease` to `/data/local/tmp/.multi-droid-desk`, because the old
name only described the lease mechanism, not the queueing, reclaim and maintenance gating
around it. Two things to do on each device:

```bash
# 1. drop the old copy so only one skill answers
rm -rf ~/.workbuddy/skills/android-device-lease

# 2. clear any lease an older agent left behind, then re-check
adb -s <serial> shell rm -rf /data/local/tmp/.android-agent-lease
python ~/.workbuddy/skills/multi-droid-desk/scripts/desk.py doctor
```

`doctor` warns when a pre-1.1 registry still holds a live lease, so a device won't quietly sit
there with an invisible owner. It never migrates or deletes the old directory on its own —
adopting it silently would let two path conventions race for the same device.

Requires `adb` on `PATH` (or `ANDROID_HOME`/`ANDROID_SDK_ROOT` set) and Python 3.8+.
No third-party packages.

Verify the host and every attached device can host the registry (no device argument — it
checks them all):

```bash
python ~/.workbuddy/skills/multi-droid-desk/scripts/desk.py doctor
```

## Quick start

```bash
LEASE=~/.workbuddy/skills/multi-droid-desk/scripts/desk.py

python "$LEASE" list                                            # who holds what
python "$LEASE" acquire -d 21503 --mode interactive \
    --task "tap through checkout" --eta 300                     # take it
python "$LEASE" heartbeat -d 21503 --lease L-abc123             # keep it alive
python "$LEASE" release   -d 21503 --lease L-abc123 --outcome ok
```

Or bracket a command so the lease can never leak:

```bash
python "$LEASE" run -d 21503 --mode analysis --task "trace cold start" --eta 600 -- \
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
python "$LEASE" maintain -d 21503 --kind reboot --reason "kernel params" --wait 180
```

It closes the door first (new acquires get exit 6), asks holders to wrap up, and only acts once
they have drained. If they do not drain in `--wait`, **nothing happens** and the door reopens.
`--force` interrupts them; use it only for a wedged agent.

## Repository layout

```
multi-droid-desk/            # the skill package — this is what gets published
├── SKILL.md                     # frontmatter + agent-facing instructions
├── _skillhub_meta.json          # marketplace metadata (zh/en descriptions, examples, tags)
├── assets/icon.png              # 512x512 listing icon
├── references/patterns.md       # heartbeat loops, fan-out, CI, troubleshooting
└── scripts/desk.py             # the implementation, stdlib only
scripts/build_skillhub.py        # validate + build the uploadable zip
.github/workflows/build.yml      # CI: validate on PR, build on main, release on tag
```

## Publishing

`scripts/build_skillhub.py` is the single build entry point, used identically on your
machine and in CI:

```bash
python scripts/build_skillhub.py --check-only    # validate only
python scripts/build_skillhub.py                 # validate + write dist/multi-droid-desk.zip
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
attaches `multi-droid-desk.zip` plus a `.sha256` to a GitHub Release. Download that zip and
upload it in the SkillHub console as-is — **do not unzip it first, and do not re-zip the
extracted folder**, or the required `multi-droid-desk/SKILL.md` root layout is lost.

## Development

```bash
python -m py_compile multi-droid-desk/scripts/desk.py
python multi-droid-desk/scripts/desk.py doctor
```

Build the uploadable zip with `python scripts/build_skillhub.py` — see
[Publishing](#publishing) for what it checks.

## License

MIT — see [LICENSE](multi-droid-desk/LICENSE).
