# Patterns

Recipes and reasoning for the situations that come up when several agents share devices.

`SKILL.md` carries the rules and the tables; this file carries the scripts, the multi-step
sequences, and the explanations of *why* the tool behaves the way it does. Where the two
overlap, `SKILL.md` wins — read it first.

---

## 1. Heartbeat loop for a long task

Any task that can outlive the TTL (150s default) needs a heartbeat. Run one in the background
while your main work proceeds.

```bash
# $DROID is the script path (MULTI_AGENT_DROID_DESK wins if set); an occupancy id is $LID.
# Point it at wherever the skill is installed.
DROID="${MULTI_AGENT_DROID_DESK:-$HOME/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py}"
LID=$(python "$DROID" acquire --device 21503 --mode analysis --task "trace cold start" \
        --eta 900 --json | python -c 'import json,sys;print(json.load(sys.stdin)["lease"])')

# heartbeat every 45s until the work is done
( while sleep 45; do
    python "$DROID" heartbeat --device 21503 --lease "$LID" >/dev/null || exit 0
  done ) &
HB=$!

# ... your actual work, WITHOUT calling desk.py again on this device ...
adb -s 21503 logcat -d -t 200 > /tmp/logcat.txt

kill $HB 2>/dev/null
python "$DROID" release --device 21503 --lease "$LID" --outcome ok
```

If the heartbeat exits non-zero, the lease is gone (`LOST`) — stop touching the device.

**Do not nest `run` inside a lease you already hold.** `run` acquires its own lease, and two
exclusive leases on one device conflict even when they belong to the same agent — the inner call
queues behind your own outer lease and times out:

```
QUEUED exclusive conflict: <you> holds analysis (outer)
TIMEOUT - nothing was taken
```

Two leases from one agent are only allowed within the *concurrent* class (`background`,
`shared`). So pick one style per task: either **`run` on its own** (recommended — acquire,
work and release in one call, and it releases even when your work throws),

```bash
python "$DROID" run --device 21503 --mode analysis --task "trace cold start" --eta 900 -- \
  bash -c 'adb -s 21503 shell am force-stop com.example && adb -s 21503 logcat -c && adb -s 21503 shell am start -n com.example/.Main'
```

or **acquire + background heartbeat + release** as above when the work is a long multi-step
session you want to keep alive. Never both on the same device.

**One caveat on `run`'s exit code.** It returns the *inner command's* exit code, so the numbers
collide with the tool's own: "could not acquire" and "the command exited 4" both surface as 4.
That is fine for a human reading the output (a failed acquire prints `TIMEOUT`/`BUSY` and takes
nothing), but a script that *branches on 4* must use `--json`, where the two cases are
unambiguous: a failed acquire prints nothing and exits before the JSON exists, while a completed
run always emits one object carrying `{"rc": <inner code>}`.

```bash
OUT=$(python "$DROID" run --device 21503 --mode analysis --task "suite" --json -- my-suite)
RC=$?
if [ -z "$OUT" ]; then echo "never got the device (rc=$RC)"; exit 1; fi
echo "suite returned $(echo "$OUT" | python -c 'import json,sys;print(json.load(sys.stdin)["rc"])')"
```

---

## 2. Fan out across several devices

When more than one device is online, per-device leases are independent, so N agents can work
in parallel — one per device.

```bash
for S in $(adb devices | awk 'NR>1 && $2=="device"{print $1}'); do
  python "$DROID" acquire --device "$S" --mode interactive \
    --task "screenshot audit on $S" --eta 180 --wait 60 &
done
wait
```

Or pick the first free device instead of pinning a serial:

```bash
for S in $(adb devices | awk 'NR>1 && $2=="device"{print $1}'); do
  if python "$DROID" acquire --device "$S" --mode background --task "install" --eta 120 --wait 0 >/dev/null 2>&1; then
    echo "using $S"; export ANDROID_SERIAL=$S; break
  fi
done
```

The user's explicit device choice always overrides this loop — ask before substituting another
device for the one they named.

---

## 3. Choosing a mode when the task is ambiguous

Ask: *if another agent did this at the same time, would my result be wrong?*

- Install + UI test → the UI test is `interactive`; the install should be `background` and will
  queue behind it, which is correct: an install mid-walkthrough breaks the walkthrough.
- Logcat capture + app relaunch → both want `analysis`; they must not overlap, because the
  relaunch is what produces the log.
- Two independent screenshot audits → the first is `interactive` (it may tap), the second should
  wait. If neither taps, both can be `shared`.
- Reverse engineering with frida → always `analysis`. A background `install` completing on top
  of your trace invalidates the trace.

When in doubt, pick the exclusive mode. Over-serialising costs time; under-serialising costs a
corrupted run and a confusing flaky test.

---

## 4. CI / headless agents

CI agents usually have no human, so `--wait` should be bounded and the fallback explicit.

```bash
python "$DROID" acquire --device "$ANDROID_SERIAL" --mode interactive \
  --task "instrumentation suite" --eta 600 --wait 300 --agent "ci-$CI_JOB_ID"
RC=$?
if [ $RC -eq 4 ]; then echo "device busy after 5 min, failing the job"; exit 1; fi
if [ $RC -ne 0 ]; then echo "acquire failed with $RC"; exit $RC; fi
```

Set `--agent` to something identifying (job id, branch name) so humans reading `list` know who
to talk to. Default agents look like `user@host:pid`, which is accurate but anonymous.

---

## 5. Several branches of the same project

Two worktrees, two agents, one device. Give each a stable agent id so the registry reads well:

```bash
export LEASE_AGENT="feat-login/$(git rev-parse --abbrev-ref HEAD)"
```

`list` then shows `feat-login/main` versus `feat-login/checkout`, and a human can decide which
one to preempt.

---

## 6. Inspecting state without the tool

When `desk.py` itself is unavailable, the registry is plain files under one directory per device:

```bash
D=/data/local/tmp/.multi-agent-droid-desk/dev/127.0.0.1_21503
adb -s 127.0.0.1:21503 shell "cat $D/owner"        # JSON record of an exclusive holder
adb -s 127.0.0.1:21503 shell "ls -1 $D/readers"    # one JSON record per concurrent holder
adb -s 127.0.0.1:21503 shell "cat $D/events.jsonl" # append-only history
```

`owner` only exists while someone holds the device, so an absent file is the normal "FREE"
state — not a broken registry. `maintenance` and `preempt` appear in the same directory when a
barrier is up or a takeover has been requested.

Quote the whole remote command. An unquoted Android absolute path gets rewritten by Git Bash on
Windows into a local `C:/…` path and the `ls` fails with a confusing "No such file".

Read-only inspection is safe. Never `rm` a holder file: you would bypass the gate and two
agents could end up believing they own the device. Use `release` / `steal` / `gc` instead —
they go through the gate and write the corresponding event.

---

## 7. Reboot and other session-destroying operations

A reboot is not "exclusive plus". It invalidates every session on the device — installs in
flight, tracers, UI automation, logcat tails. `maintain` handles it:

```bash
# confirm with the user first, then:
python "$DROID" maintain --device 21503 --kind reboot --reason "kernel params" --wait 180
```

What happens, in order:

1. A barrier file is written under the gate, so no new `acquire` can slip in.
2. Existing holders are told via the preemption marker; their next heartbeat prints
   `STOP SOON: ... is waiting to reboot this device`.
3. We poll until no live holders remain, or `--wait` expires.
4. Only then is the action issued.

If step 3 times out, **nothing happened** and the door reopens (exit 4). That is the safe
failure: a cancelled reboot is cheap, a reboot under a running tracer is not.

Variants:

```bash
# drain, but do the action yourself (e.g. flash a partition from the host)
python "$DROID" maintain --device 21503 --kind reboot --hold
# ... your operation ...
python "$DROID" maintain --device 21503 --cancel --lease maint-101530-abcd

# a wedged agent is blocking the drain
python "$DROID" maintain --device 21503 --kind reboot --force --reason "收工"

# non-boot device-wide change, executed for you
python "$DROID" maintain --device 21503 --kind remount --command "mount -o rw,remount /system"
```

**Why the door, and not just a high-priority exclusive lease?** An exclusive lease makes
others wait for you to *finish*, then they proceed happily on a device that is about to be
wiped. A barrier says "do not start at all", which is what you actually mean. It also closes
the arrival race: with only priority, new background jobs keep showing up and the drain never
converges.

**After a reboot**, `/data/local/tmp` survives but every lease is gone, so the barrier would
keep the device closed forever. The barrier records the `boot_id` it was written under; on the
next boot the id differs and the barrier clears itself. If you see `CLOSED` on a device that
clearly has no one on it, this is what handles it — no manual cleanup.

---

## 8. Keeping the token cost down

The rules are in `SKILL.md`; these are the shapes they are meant to prevent.

```bash
# one call: acquire, work, release — no chance to leak, no second round trip
python "$DROID" run --device 21503 --mode analysis --task "collect dumpsys" --eta 300 -- \
  adb -s 21503 shell dumpsys activity > /tmp/a.txt

# instead of polling list in a loop, let acquire wait for you
python "$DROID" acquire --device 21503 --mode interactive --task "verify login" --eta 240 --wait 600
```

Anti-patterns:

```bash
# BAD: burns two round trips per iteration and can still lose the race
while true; do python "$DROID" list | grep FREE && break; sleep 5; done

# BAD: the acquire already told you the lease id and that it succeeded
LID=$(python "$DROID" acquire ... ) && python "$DROID" status --device 21503

# BAD: parsing prose when an exit code exists
python "$DROID" acquire ... | grep -q ACQUIRED || exit 1
```

Use `--json` when you genuinely need fields; it is a compact projection (no cwd/pid/host/
timestamps) precisely so that machine consumption stays cheap. `run --json` is the one to reach
for inside a script: stdout carries exactly one object **after** the work finishes
(`{ok, lease, device, held_sec, outcome, rc}`), and the wrapped command's own stdout is moved to
stderr so it cannot corrupt that object. Redirect `2>/dev/null` if you do not want it.

---

## 9. Devices appearing and disappearing

Phones get unplugged, emulators get started mid-session, USB hubs drop. The `SKILL.md` table
says what to do; the reason all of it is cheap is one architectural fact: **the registry lives
on the device**, so while a device is away nothing about its leases changes. Everything below
was already free.

**Why a brief disconnect needs no action.** Your heartbeat merely goes stale for a moment. If the
gap is shorter than the TTL (150s), the lease is untouched and you continue. This is why the tool
does not watch for disconnects: a watcher would kill good leases on every hiccup.

**Why "whichever device is free" needs a name, not a loop.** Omitting `--device` works only while
exactly one device is attached, so a command that worked all morning breaks the moment a second
one is plugged in:

```bash
# BAD: silently changes meaning when a second device appears
python "$DROID" acquire --mode background --task build --eta 120

# GOOD: always name it
python "$DROID" acquire --device 21503 --mode background --task build --eta 120
```

When you genuinely mean "any free one", use a **pool**, not a hand-rolled scan — the pool also
remembers your last device and queues across members:

```bash
python "$DROID" pool add lab --match 21503 --match d7b5cbfe
python "$DROID" acquire --pool lab --mode background --task build --eta 120
```

### Long disconnect (unplugged and walked away, or rebooting)

Wait for it, then resume the **same lease**:

```bash
python "$DROID" wait-online --device 21503 --timeout 600
python "$DROID" heartbeat --device 21503 --lease "$LID"     # still mine? usually yes
```

`--ready` additionally waits for `sys.boot_completed=1`. Worth using after a reboot before
installing anything: adb accepts commands while the framework is still starting, and
`adb install` failures in that window are misleading.

Exit 7 vs 5 is the distinction that matters:

```bash
python "$DROID" heartbeat --device "$S" --lease "$LID" --online-wait 120
case $? in
  0) echo "still mine, continue" ;;
  5) echo "lease gone - re-acquire before touching anything" ;;
  7) echo "device never came back - nothing was lost, try again later" ;;
esac
```

Treating 7 as 5 is the expensive error: you abandon a lease you still hold, and the device
stays blocked by your own ghost until the TTL expires.

### What the tool deliberately does NOT do

- **No `adb track-devices` watcher.** It would need a long-running process per agent, and it
  would misfire on `adb kill-server`, network blips, and USB power saving. TTL reclaim already
  covers the case that actually matters (an agent that died while holding the device).
- **No automatic lease cleanup on disconnect.** A disconnect is not evidence the work stopped.
  Killing the lease would let another agent start work on a device that is about to come back
  and resume mid-operation.
- **No device hotplug events in `list`.** It shows current state; polling it is what
  `wait-online` exists to replace.

---

## 10. Something broke

Start from the exit code; it is the whole diagnosis in one integer.

| exit | means | do |
|---|---|---|
| `0` | you hold it (or the command completed) | proceed |
| `4` | busy, timed out, or maintenance in progress | check `status` once: live heartbeat → wait or do host work; heartbeat age > ttl → `STALE`, the next `acquire` reclaims it on its own; heartbeat fresh but the task is stuck → `steal --force` and tell the user. Exit 4 carrying a `--reason` means someone is rebooting: wait, do not steal |
| `5` | your lease is gone (reclaimed or stolen) | stop touching the device. A lapsed lease cannot be revived; re-acquire |
| `6` | the maintenance action failed and the door stayed closed **on purpose** | `maintain --cancel`, then retry |
| `7` | device unreachable — this is **not** "your lease is gone" | `wait-online`, then retry the same lease id |
| `1` | usage error, or the device could not be prepared | read the message; `doctor` |

Two failure families that look like arbitration bugs but are not:

- **adb itself says "device busy" / "device offline"** — transport, not arbitration. Check
  `adb devices`; no lease will fix it.
- **`gate busy`** — a contention burst on the registry lock. It retries internally; if it
  persists, `status`, then `gc`.

`doctor` answers the last class: `cannot create the registry` or `registry not writable` means
`/data/local/tmp` is locked down on this build — stop trusting arbitration there and fall back
to `ANDROID_SERIAL` discipline. `mkdir not atomic` means the filesystem breaks the one guarantee
the whole design rests on; do not use this skill on that device.

---

## What this does not cover

- **A human physically holding the phone.** No lease knows that.
- **Transport contention.** `adb server` handles it; several agents can share it.
- **App state under `shared`.** Two `shared` holders can still fight over app state. `shared`
  means "read-only in intent", not "guaranteed consistent". Use an exclusive mode for that.
- **Multiple hosts.** The registry is on the device, so it works across machines that can
  adb into the same device — as long as both reach `/data/local/tmp`. USB and wireless both do.

