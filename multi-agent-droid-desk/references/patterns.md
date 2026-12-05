# Patterns

Concrete recipes for the situations that come up when several agents share devices.

---

## 1. Heartbeat loop for a long task

Any task that can outlive the TTL (150s default) needs a heartbeat. Run one in the background
while your main work proceeds.

```bash
# Point this at wherever the skill is installed; MULTI_AGENT_DROID_DESK wins if set.
LEASE="${MULTI_AGENT_DROID_DESK:-$HOME/.workbuddy/skills/multi-agent-droid-desk/scripts/desk.py}"
LID=$(python "$LEASE" acquire --device 21503 --mode analysis --task "trace cold start" \
        --eta 900 --json | python -c 'import json,sys;print(json.load(sys.stdin)["lease_id"])')

# heartbeat every 45s until the work is done
( while sleep 45; do
    python "$LEASE" heartbeat --device 21503 --lease "$LID" >/dev/null || exit 0
  done ) &
HB=$!

# ... your actual work ...
python "$LEASE" run --device 21503 --mode analysis --task x --eta 900 -- \
  adb -s 21503 logcat -d -t 200 > /tmp/logcat.txt

kill $HB 2>/dev/null
python "$LEASE" release --device 21503 --lease "$LID" --outcome ok
```

If the heartbeat exits non-zero, the lease is gone (`LOST`) — stop touching the device.

**Prefer `run` when you can.** It brackets the command and releases even if your work throws:

```bash
python "$LEASE" run --device 21503 --mode analysis --task "trace cold start" --eta 900 -- \
  bash -c 'adb -s 21503 shell am force-stop com.example && adb -s 21503 logcat -c && adb -s 21503 shell am start -n com.example/.Main'
```

---

## 2. Fan out across several devices

When more than one device is online, per-device leases are independent, so N agents can work
in parallel — one per device.

```bash
for S in $(adb devices | awk 'NR>1 && $2=="device"{print $1}'); do
  python "$LEASE" acquire --device "$S" --mode interactive \
    --task "screenshot audit on $S" --eta 180 --wait 60 &
done
wait
```

Or pick the first free device instead of pinning a serial:

```bash
for S in $(adb devices | awk 'NR>1 && $2=="device"{print $1}'); do
  if python "$LEASE" acquire --device "$S" --mode background --task "install" --eta 120 --wait 0 >/dev/null 2>&1; then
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
python "$LEASE" acquire --device "$ANDROID_SERIAL" --mode interactive \
  --task "instrumentation suite" --eta 600 --wait 300 --agent "ci-$CI_JOB_ID"
RC=$?
if [ $RC -eq 4 ]; then echo "device busy after 5 min, failing the job"; exit 1; fi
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

When the tool is unavailable, the registry is readable by hand:

```bash
adb shell cat /data/local/tmp/.multi-agent-droid-desk/dev/127.0.0.1_21503/owner
adb shell ls  /data/local/tmp/.multi-agent-droid-desk/dev/127.0.0.1_21503/readers
adb shell cat /data/local/tmp/.multi-agent-droid-desk/dev/127.0.0.1_21503/events.jsonl
```

Read-only inspection is safe. Never `rm` a holder file: you would bypass the gate and two
agents could end up believing they own the device.

---

## 7. Troubleshooting decision tree

```
Command fails on the device?
├─ "device busy" / "device offline" from adb itself
│    → different problem: physical/transport, not arbitration. Check `adb devices`.
├─ desk.py reports BUSY
│    ├─ `status` shows a live heartbeat, sensible task   → wait, or do host-side work
│    ├─ `status` shows heartbeat age > ttl                → STALE; next acquire reclaims it
│    └─ `status` shows heartbeat fresh but task is stuck   → `steal --force`, tell the user
├─ desk.py reports "gate busy"
│    → contention burst. It retries internally; if it persists, `status`, then `gc`.
├─ heartbeat reports LOST
│    → you were reclaimed or stolen. Stop touching the device. Re-acquire if still needed.
└─ "cannot create the registry"
     → run `doctor`. /data/local/tmp is not writable on some hardened builds.
```

---

## 8. Reboot and other session-destroying operations

A reboot is not "exclusive plus". It invalidates every session on the device — installs in
flight, tracers, UI automation, logcat tails. `maintain` handles it:

```bash
# confirm with the user first, then:
python "$LEASE" maintain --device 21503 --kind reboot --reason "kernel params" --wait 180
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
python "$LEASE" maintain --device 21503 --kind reboot --hold
# ... your operation ...
python "$LEASE" maintain --device 21503 --cancel --lease maint-101530-abcd

# a wedged agent is blocking the drain
python "$LEASE" maintain --device 21503 --kind reboot --force --reason "收工"

# non-boot device-wide change, executed for you
python "$LEASE" maintain --device 21503 --kind remount --command "mount -o rw,remount /system"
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

## 9. Keeping the token cost down

Every call an agent makes is a round trip that lands in the context window. This skill is used
often, so its per-call output is deliberately terse.

```bash
# one call: acquire, work, release — no chance to leak, no second round trip
python "$LEASE" run --device 21503 --mode analysis --task "collect dumpsys" --eta 300 -- \
  adb -s 21503 shell dumpsys activity > /tmp/a.txt

# instead of polling list in a loop, let acquire wait for you
python "$LEASE" acquire --device 21503 --mode interactive --task "verify login" --eta 240 --wait 600
```

Anti-patterns:

```bash
# BAD: burns two round trips per iteration and can still lose the race
while true; do python "$LEASE" list | grep FREE && break; sleep 5; done

# BAD: the acquire already told you the lease id and that it succeeded
LID=$(python "$LEASE" acquire ... ) && python "$LEASE" status --device 21503

# BAD: parsing prose when an exit code exists
python "$LEASE" acquire ... | grep -q ACQUIRED || exit 1
```

Use `--json` when you genuinely need fields; it is a compact projection (no cwd/pid/host/
timestamps) precisely so that machine consumption stays cheap.

---

## 10. Devices appearing and disappearing

Phones get unplugged, emulators get started mid-session, USB hubs drop. The rule: **the
registry lives on the device**, so while a device is away nothing about its leases changes.
That single fact makes most of this trivial — and makes most "reconnect helpers" harmful.

### A new device shows up

Nothing to do. Leases are per-device; a freshly attached device has no registry and starts
FREE. The only real risk is a command that relied on "there is exactly one device":

```bash
# BAD: worked all morning with one device, breaks the moment a second is plugged in
python "$LEASE" acquire --mode background --task build --eta 120

# GOOD: always name it
python "$LEASE" acquire --device 21503 --mode background --task build --eta 120
```

If you want "whichever device is free", pick explicitly instead of relying on ambiguity:

```bash
for S in $(adb devices | awk 'NR>1 && $2=="device"{print $1}'); do
  if python "$LEASE" acquire --device "$S" --mode background --task x --eta 120 --wait 0 >/dev/null 2>&1; then
    echo "using $S"; export ANDROID_SERIAL=$S; break
  fi
done
```

### Brief disconnect (jitter, sleep/wake, adb server restart)

**Do nothing.** Your lease is still valid; its heartbeat merely goes stale for a moment. If
the gap is shorter than the TTL (150s), the lease is untouched and you continue. This is why
the tool does not watch for disconnects: a watcher would kill good leases on every hiccup.

### Long disconnect (unplugged and walked away, or rebooting)

Wait for it, then resume the **same lease**:

```bash
python "$LEASE" wait-online --device 21503 --timeout 600
python "$LEASE" heartbeat --device 21503 --lease "$LID"     # still mine? usually yes
```

`--ready` additionally waits for `sys.boot_completed=1`. Worth using after a reboot before
installing anything: adb accepts commands while the framework is still starting, and
`adb install` failures in that window are misleading.

Exit 7 vs 5 is the distinction that matters:

```bash
python "$LEASE" heartbeat --device "$S" --lease "$LID" --online-wait 120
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

## 11. Something broke

```
Is adb itself healthy?
├─ `adb devices` shows nothing / offline     → exit 7. Not a lease problem. `wait-online`.
├─ exit 4 with a reason                     → someone is working. Wait or do host work.
├─ exit 4 with "maintenance in progress"    → someone is rebooting. Wait, or ask.
├─ exit 5                                   → your lease was reclaimed/stolen. Stop.
├─ exit 6                                   → the maintenance action failed and the door
│                                             stayed closed on purpose. `maintain --cancel`.
├─ exit 7                                   → device unreachable. Your lease probably survives:
│                                             wait, then retry the same lease id.
├─ `doctor` reports `mkdir not atomic`      → do not trust arbitration on this device.
└─ `doctor` reports registry not writable   → /data/local/tmp is locked down. Fall back to
                                              ANDROID_SERIAL discipline and tell the user.
```

## What this does not cover

- **A human physically holding the phone.** No lease knows that.
- **Transport contention.** `adb server` handles it; several agents can share it.
- **App state under `shared`.** Two `shared` holders can still fight over app state. `shared`
  means "read-only in intent", not "guaranteed consistent". Use an exclusive mode for that.
- **Multiple hosts.** The registry is on the device, so it works across machines that can
  adb into the same device — as long as both reach `/data/local/tmp`. USB and wireless both do.

