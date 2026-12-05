# Changelog

All notable changes to this skill are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **GUI install moved after manual install, and now has a screenshot.** It used to sit before the
  manual steps, which read as "try this first" — but the marketplace listing and the manual clone
  land the skill in the same place, so the order implied a preference that does not exist. Manual
  is the path that works everywhere including CI; GUI is the shortcut for people already in
  WorkBuddy, so it now follows.
- The GUI section calls out two things the screenshot makes easy to misread: the **推荐**
  (Recommended) tab is selected by default and shows `0` results, while the real listing sits under
  the **SkillHub** tab; and the install control is the `+` on the card's right edge, not the title.
  Both were observed on the actual marketplace screen, and either one can make a user conclude the
  skill is missing when it is right there.

---

## [1.6.0] - 2026-12-05

### Changed

- **Display name is `Multi-Agent Android Desk`.** The product name was `Multi-Agent Droid Desk`,
  and "droid" only half-does the job: it is a synonym for Android, not the word people type into a
  search box when they want a tool that manages Android devices across agents. The display name,
  both README titles, the install prompt and the marketplace card now say Android outright.

### Identifier names deliberately unchanged

The rename stops at the display name. These still say `droid`:

| Thing | Why it stays |
|---|---|
| package slug `multi-agent-droid-desk` | it is the install directory name; renaming it orphans every existing install |
| `/data/local/tmp/.multi-agent-droid-desk` | the on-device registry; renaming it makes two agents on the same phone blind to each other's leases |
| `%LOCALAPPDATA%\multi-agent-droid-desk`, `$XDG_STATE_HOME/...` | the host-side index holding pools and affinity |
| `MULTI_AGENT_DROID_DESK_STATE` | an environment variable people already have in their shell profiles and CI configs |
| the GitHub repository and the zip | release continuity; the old clone URL keeps resolving |

A half-renamed identifier is worse than either extreme: agents that resolve different registry
paths do not block each other, and neither of them reports an error — they just quietly stop
seeing the same truth, which is the exact failure this skill exists to prevent.

---

## [1.5.1] - 2026-12-05

### Changed

- **Repository layout moved to `skills/multi-agent-droid-desk/`.** The skill package used to sit
  at the repo root as `multi-agent-droid-desk/`, which put a skill directory next to `scripts/`,
  `assets/` and the CI workflow with nothing in the tree saying which was the shipped unit. Every
  other skill published from this account uses `skills/<name>/`, and the convention earns its keep
  the moment a second skill joins the repo: the install step and the packaging script already
  know where to look, so adding one is a directory copy rather than a script edit.
- `build_skillhub.py` now derives `SKILL_DIR` from `REPO_ROOT / "skills" / SKILL_NAME` instead of a
  hardcoded folder name, and its "file is missing" messages name the real path.

### Unchanged on purpose

- The packaged zip is byte-identical to 1.5.0 (`sha256 04ce1456…`): no file inside the skill
  package changed, only where it sits in the repo. The version is bumped anyway because a tag
  describes a source tree, and a tag must point at the layout the READMEs describe — leaving the
  new layout reachable only from an unreleased commit means the install instructions and the
  newest tag disagree.
- The one path users see, `~/.workbuddy/skills/multi-agent-droid-desk/`, does not move, so
  existing installs keep working without re-installing.

---

## [1.5.0] - 2026-12-05

### Changed

- **One name, no Chinese alias.** The project and the skill are called
  `Multi-Agent Droid Desk` everywhere — frontmatter, marketplace metadata, READMEs. The Chinese
  name 多 Agent 安卓工位 is gone. It was a translation, and applied to a product whose domain
  words (multi-agent, droid, desk) all read better in the original; a second name also meant
  two titles to keep in sync in every listing and card. `display_name` now carries the English
  name and `display_name_en` is retired, so `build_skillhub.py` stopped requiring it. Chinese
  documentation is unaffected: `README.zh-CN.md` and `description_zh` stay, they just no longer
  rename the product.
- Both READMEs rewritten around the reader's problem instead of the naming history. The
  `Why this name` section ran 48 lines — longer than the install instructions — and argued a
  decision the code had already settled. That reasoning lives in this changelog now, where
  design history belongs.

---

## [1.4.0] - 2026-12-05

Runnable docs, a complete listing, and `run --json` that a script can parse.

### Added

- Frontmatter now carries the marketplace fields a listing needs: `display_name`
  (多 Agent 安卓工位), `display_name_en`, `description_zh`, `description_en`, `author`, and
  `tags`. Previously only the bare `name`/`description` pair existed, so the card had no title
  and no Chinese blurb.
- `skills.sh.json` with a grouping entry, and a root-level `LICENSE` and `assets/` so the repo
  is self-describing outside the skill folder.
- READMEs gained a 512px icon, a one-line positioning statement, and three install paths
  (one-click agent instruction, WorkBuddy GUI, manual) plus a verification step.
- `run --json` now emits exactly one summary object on stdout, after the work finishes, carrying
  `{ok, lease, device, held_sec, outcome, rc}`. The wrapped command's stdout moves to stderr
  rather than being discarded. This also disambiguates "could not acquire" from "the command
  exited 4", which both surface as exit 4 otherwise.
- `references/patterns.md` gained a snippet showing how to branch on a failed acquire versus a
  failed command using the `rc` field.

### Changed

- Documentation variable for the script path is `$DROID`, not `$LEASE`. It held a path, but sat
  next to `--lease <id>` in every example, and two different things sharing a word is a trap in
  copy-paste docs. `$LID` and `--lease <id>` keep the ids.
- `maintain --kind` is optional at parse time and validated at run time, because `--cancel`
  never read it. Cancelling a barrier no longer demands a flag it cannot influence.
- `references/patterns.md` stopped repeating `SKILL.md`. Two overlapping troubleshooting trees
  and a third copy of the disconnect rules were merged into one exit-code table, and the file
  now states the split: `SKILL.md` carries the rules, it carries recipes and rationale.

### Fixed

- `references/patterns.md` read `["lease_id"]` from `acquire --json`; the key is `lease`. Every
  reader who copied that line got a `KeyError`.
- Pattern 1 nested `desk.py run` inside a lease it already held, deadlocking against itself
  (`QUEUED ... TIMEOUT`) because two exclusive leases conflict even within one agent.
- The English README was titled `Multi-Droid Agent Desk`, a name that lost the rename.
- `SKILL.md` claimed 16 subcommands; there are 17.
- `build_skillhub.py` now fails when `display_name`, `display_name_en`, `description_zh`,
  `description_en` or `author` is missing, so a future edit cannot silently ship a nameless
  listing. Verified by deleting all five and confirming six failures.

---

## [1.3.0] - 2026-12-05

Device pools, plus the final name.

### Added

- `pool add|list|remove|prune` to define "any of these devices will do" groups per project,
  matched by serial, prefix, model or substring. A `--match` that hits more than one device is
  rejected rather than expanded, since handing out a device the caller never included is what
  produces wrong test results.
- `acquire --pool NAME` picks a free member and queues across the whole pool when all are taken,
  waking within seconds of any member being released.
- Per-agent affinity: a pool remembers the device an agent used last and returns to it when it is
  free, so follow-up tasks reuse a prepared environment. `--sticky` waits for that device instead
  of moving to a free one; `--sticky-default` makes it the pool's rule.
- Stale affinity entries are pruned by `pool prune [--days N]`, so throwaway sessions do not grow
  the index forever.

### Changed

- **Name: `multi-agent-droid-desk`.** Subject first (`multi-agent`), then the vertical
  (`droid`), then the metaphor (`desk`). Earlier in development it was `android-device-lease`,
  which named one mechanism while the skill also owns queueing, crash reclaim, pools and
  maintenance gating; then `multi-droid-desk`, which read as multi-*device* — the wrong axis.
  Nothing had been published under either name, so this is not a migration, just the name the
  first release carries. Chinese name: **多 Agent 安卓工位**.
- **Chinese terminology: 占用, not 租约.** The rename rejected `android-device-lease` precisely
  because leasing is one mechanism, not the purpose — then the Chinese prose kept 租约 as its
  leading noun, smuggled the old framing back in. Chinese text now says 占用 throughout
  (取占用, 释放占用, 占用到期被回收, 占用登记簿), which is also what Android developers in China
  already say and what the trigger words in the description use. 工位 now stays where it belongs:
  the name and the opening metaphor. English keeps *lease*, because it is the precise technical
  term that `lease_id` and `acquire`/`release` are built on.
- Every user-visible identifier follows the name, with no aliases left behind: on-device registry
  `/data/local/tmp/.multi-agent-droid-desk`, environment variable `MULTI_AGENT_DROID_DESK`, script
  `scripts/desk.py`, package `dist/multi-agent-droid-desk.zip`.
- Host-side state (pool definitions, per-agent affinity) moved out of any single agent's private
  directory. It used to live under `~/.workbuddy/`, which is one vendor's config tree — the wrong
  home for an index that several agents, possibly from different vendors, are supposed to share.
  It now follows the platform convention: `%LOCALAPPDATA%\multi-agent-droid-desk` on Windows,
  `$XDG_STATE_HOME/multi-agent-droid-desk` (default `~/.local/state/...`) elsewhere. Set
  `MULTI_AGENT_DROID_DESK_STATE` to point several hosts at one shared index.
- Agent identity is now stable across commands. It was `user-pid`, and the pid changes on every
  invocation, so "the same agent" was not representable and affinity could not work. It now uses
  an explicit `LEASE_AGENT`, else the host session id, else user plus working directory. Short
  form is `sess-<first 8 hex>`, keeping `list` readable.
- Positioning in the metadata description now says *ordering layer for multiple agents sharing
  Android devices during development*, instead of *lease arbitration*.

### Removed

- The pre-1.1 legacy-registry probe. `doctor` used to inspect `/data/local/tmp/.android-agent-lease`
  for a leftover lease and warn about it. With no installed base, that path only ever existed on
  machines used during development, and carrying three registry conventions for zero users is
  pure cost. `doctor` now reports exactly one path.

### Fixed

- **Removed a wrong exemption.** The docs told readers to skip the skill for "single-agent work
  where nobody else holds the device". That is backwards. One agent on one device is not an
  exemption — it is the common case, and it is where you drift back to between parallel bursts.
  An agent cannot know from its own position whether another one is about to start on the same
  device, and a lease that was skipped cannot block anyone, so the exemption quietly turned
  mutual exclusion into a one-sided promise. The guidance now says: take the lease even when you
  are alone, and skip only work that never touches a device (gradle, git, editing source). This
  costs one short line per command and buys protection against a run that succeeds against
  someone else's half-finished install and reports a confident wrong answer.
- Project keys in the pool index were the raw abspath, so `C:\a\b` and `c:/a/b` were distinct
  projects and `pool list` reported "no pools" right after `pool add` had succeeded. Keys are now
  normalised to forward slashes and case-folded on Windows, with automatic migration of existing
  entries.
- The build now rejects CRLF in any packaged text file. `.gitattributes` declares `eol=lf`, but
  that only governs what Git writes: a rename performed outside Git left CRLF in the working
  tree, so Windows packed different bytes than Linux and the two hashes disagreed. This is the
  third and last source of platform drift, after entry ordering and `create_system`.

## [1.0.0] - 2026-12-05

First public release.

### Added

- Device-side lease registry at `/data/local/tmp/.multi-agent-droid-desk`, shared by every agent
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
  the required `multi-agent-droid-desk/` root layout.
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
