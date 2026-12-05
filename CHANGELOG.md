# Changelog

All notable changes to this skill are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.0] - 2026-12-05

Renamed from `android-device-lease` to `multi-droid-desk`. The old name described one mechanism
(leases) but the skill also owns queueing, crash reclaim, maintenance gating and the
`doctor`/`watch`/`log` surface — it manages shared desks during development, not just a lease
ledger. Chinese name: **多机工位**.

### Changed

- Skill, repository and package name: `multi-droid-desk`; main script `lease.py` → `desk.py`.
- On-device registry moved to `/data/local/tmp/.multi-droid-desk`.
- Environment variable `ANDROID_DEVICE_LEASE` → `MULTI_DROID_DESK`.
- Positioning in the metadata description now says *ordering layer for multiple agents sharing
  Android devices during development*, instead of *lease arbitration*.

### Added

- `doctor` warns when a pre-1.1 registry at `/data/local/tmp/.android-agent-lease` still holds a
  live lease, so a rename cannot leave a device invisibly occupied. Migration is reported, never
  performed silently: adopting the old directory automatically would let two path conventions
  race for the same device.

### Migration

Breaking for anything pinned to the old names. On each device:

```bash
rm -rf ~/.workbuddy/skills/android-device-lease
adb -s <serial> shell rm -rf /data/local/tmp/.android-agent-lease
python ~/.workbuddy/skills/multi-droid-desk/scripts/desk.py doctor
```

### Fixed

- The build now rejects CRLF in any packaged text file. `.gitattributes` declares `eol=lf`, but
  that only governs what Git writes: a rename performed outside Git left CRLF in the working
  tree, so Windows packed different bytes than Linux and the two hashes disagreed. This is the
  third and last source of platform drift, after entry ordering and `create_system`.

## [1.0.0] - 2026-12-05

First public release.

### Added

- Device-side lease registry at `/data/local/tmp/.multi-droid-desk`, shared by every agent
  that can `adb` into the device. Mutual exclusion via atomic `mkdir`, so no daemon or
  host-side lock file is needed.
- Two contention classes: `exclusive` (`interactive`, `analysis`, `exclusive`) and `concurrent`
  (`background`, `shared`), with per-mode default priorities.
- Heartbeat + TTL liveness. A lease whose owner died is reclaimed automatically; a lease that
  merely overruns its `--eta` is reported as `OVERDUE` but never revoked.
- Priority queue with polling and backoff, plus preemption notices (`STOP SOON`, `WRAP UP`)
  delivered through the heartbeat response.
- `maintain` gate for session-destroying operations (reboot, shutdown, recovery, bootloader,
  remount, wipe, custom): closes the door first, then drains holders, then acts. Draining
  timeouts leave the device untouched.
- `boot_id` generation check, so a barrier left behind by a reboot cannot lock a device forever.
- Four-level device resolution (exact serial, `_`/`:` normalisation, serial prefix, model or
  product, case-insensitive substring) with an error instead of a guess on ambiguity.
- Hot-plug handling: `--online-wait` on every device-taking command and a dedicated
  `wait-online --ready` that waits for `sys.boot_completed=1`, not just an adb connection.
  A device that disappears yields exit `7`, distinct from the exit `5` lease-lost signal.
- `run` subcommand that brackets an arbitrary host command with acquire/release so a lease
  cannot leak.
- `doctor` for host and device preflight (adb, clock, `mkdir` atomicity, writability), and
  `watch` for a live dashboard plus `log` for the per-device event history.
- Reference guide covering heartbeat loops, multi-device fan-out, headless CI use, and a
  troubleshooting decision tree.
- `scripts/build_skillhub.py`, a single build entry point that validates the package the way
  SkillHub does (single-line description, `agent_created`, version agreement, icon size and
  shape, reachable bundled paths, compilable scripts) and emits a byte-reproducible zip with
  the required `multi-droid-desk/` root layout.
- GitHub Actions CI: validation on pull requests, build plus reproducibility and runtime
  smoke test on `main`, and a release with the uploadable zip and its SHA-256 on `v*.*.*` tags.

### Fixed

- Package contents were sorted by `Path` objects, whose ordering case-folds on Windows but not
  on POSIX. The same commit therefore produced two different zips depending on the build host.
  Entries are now sorted by their POSIX relative path string.
- `create_system` in the central directory is written by `zipfile` from the host platform
  (`0` on Windows, `3` on Unix), which also broke cross-platform reproducibility. It is now
  pinned to `3`.

Together these make `scripts/build_skillhub.py` host-independent: a Linux CI run and a Windows
worktree now emit the same bytes, so the published SHA-256 is a meaningful check rather than a
build-host fingerprint.
