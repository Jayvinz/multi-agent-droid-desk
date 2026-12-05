# android-device-lease

[中文](README.zh-CN.md) | **English**

Arbitration for several agents sharing Android devices over `adb`.

One machine, two agents, one phone: while agent A taps through a checkout flow, agent B runs
`adb install` behind its back, and the screenshot that comes back is of the wrong screen. Or a
tracer dies holding the device and nobody can use it again without unplugging it.

This skill puts a **lease registry on the device itself**
(`/data/local/tmp/.android-agent-lease`), so every agent on every host that can `adb` in sees
the same truth. No daemon, no database, no host-side lock files to drift out of sync.

```
$ python scripts/lease.py list
127.0.0.1:21503          INTERACTIVE garen-5180           hb:2s      eta 5m         tap through checkout
emulator-5554            FREE      available

$ python scripts/lease.py list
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

The repo root is **not** the skill directory — the skill itself lives in `android-device-lease/`,
because the repo also carries a README, changelog and license. Clone, then link the skill
directory into your skills folder:

```bash
git clone https://github.com/Jayvinz/android-device-lease ~/src/android-device-lease
ln -s ~/src/android-device-lease/android-device-lease \
      ~/.workbuddy/skills/android-device-lease
```

On Windows without symlink privileges, copy the directory instead:

```bash
git clone https://github.com/Jayvinz/android-device-lease "$HOME/src/android-device-lease"
cp -r "$HOME/src/android-device-lease/android-device-lease" \
      "$HOME/.workbuddy/skills/android-device-lease"
```

Installing must leave `SKILL.md` exactly one level deep —
`~/.workbuddy/skills/android-device-lease/SKILL.md`. A nested
`android-device-lease/android-device-lease/` will not be picked up.

Requires `adb` on `PATH` (or `ANDROID_HOME`/`ANDROID_SDK_ROOT` set) and Python 3.8+.
No third-party packages.

Verify the host and every attached device can host the registry (no device argument — it
checks them all):

```bash
python ~/.workbuddy/skills/android-device-lease/scripts/lease.py doctor
```

## Quick start

```bash
LEASE=~/.workbuddy/skills/android-device-lease/scripts/lease.py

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
android-device-lease/            # the skill package — this is what gets published
├── SKILL.md                     # frontmatter + agent-facing instructions
├── _skillhub_meta.json          # marketplace metadata (zh/en descriptions, examples, tags)
├── assets/icon.png              # 512x512 listing icon
├── references/patterns.md       # heartbeat loops, fan-out, CI, troubleshooting
└── scripts/lease.py             # the implementation, stdlib only
scripts/build_skillhub.py        # validate + build the uploadable zip
.github/workflows/build.yml      # CI: validate on PR, build on main, release on tag
```

## Publishing

`scripts/build_skillhub.py` is the single build entry point, used identically on your
machine and in CI:

```bash
python scripts/build_skillhub.py --check-only    # validate only
python scripts/build_skillhub.py                 # validate + write dist/android-device-lease.zip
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

CI validates, builds, asserts reproducibility, smoke-tests `lease.py` from inside the zip, and
attaches `android-device-lease.zip` plus a `.sha256` to a GitHub Release. Download that zip and
upload it in the SkillHub console as-is — **do not unzip it first, and do not re-zip the
extracted folder**, or the required `android-device-lease/SKILL.md` root layout is lost.

## Development

```bash
python -m py_compile android-device-lease/scripts/lease.py
python android-device-lease/scripts/lease.py doctor
```

Build the uploadable zip with `python scripts/build_skillhub.py` — see
[Publishing](#publishing) for what it checks.

## License

MIT — see [LICENSE](android-device-lease/LICENSE).
