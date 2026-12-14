# Ordivon native update discovery R2

Date: 2026-10-19.

## Decision

Reuse the installed native package-manager update probes. This is a scheduled
**read-only update-discovery** capability, not an unattended OS or production
release worker. GitHub Dependabot already opens package update PRs for
GitHub Actions, uv, npm/pnpm, Cargo, Workstation/OpenXML Nix flakes and Codex CLI.

At this node:

| Surface | Native discovery | State at initial census |
| --- | --- | --- |
| Arch Linux | `checkupdates --nocolor` from pacman-contrib | Installed; real probe found available updates |
| mise runtime tools | `mise outdated --json` | Installed; current root-project request range had no updates |
| Podman container images | `podman auto-update --dry-run --format json` | Installed; no eligible autoupdate-labelled containers |
| Windows Update | Microsoft Windows scheduled update tasks | Present; service account inspection only, effectiveness unqualified |
| Windows desktop applications | `winget upgrade` | Not available to current limited Windows Runtime principal; App Installer not present for that principal |

**Do not** enable `podman-auto-update.timer`: unlike this discovery dry-run,
that upstream timer can pull images and restart production containers. Podman
lifecycle/release acceptance remains separate.

## Composition and effects

`platform/workstation/tools/update_candidate_report.py` runs exact bounded
native tool probes. It does not parse private provider credentials, install
packages, update lockfiles, restart applications, or create a second software
updater. It generates a minimal JSON envelope with source, timestamp,
per-source candidate counts and an explicit `UNKNOWN` or `missing` when a
probe cannot determine version standing.

The Arch `checkupdates` exit code **2** means no available updates, while
other errors mean **UNKNOWN**. Mise now discovers **all Git-tracked `mise.toml` / `.mise.toml` files** using `git ls-files -z`, then uses the upstream `mise outdated --bump --json --local` per project. Four native probes run concurrently with a 12-second per-scope limit and a maximum of 64 scanned configurations. Failures, invalid paths and scopes outside the bounded limit are explicit `partial` / `unknown` coverage, never treated as `current`. The `bump` flag surfaces new versions even when current exact pins would hide them.
The Podman result `no_eligible_containers` must not be displayed as
"every container image is up to date".

Native systemd unit/timer:

- `platform/workstation/systemd/ordivon-update-discovery.service`
- `platform/workstation/systemd/ordivon-update-discovery.timer`

The timer runs daily with a randomized delay, storing private atomic JSON
under `/var/lib/ordivon-update-discovery/current.json`. Only one known
oneshot service does the three bounded checks; systemd remains the scheduler.
Outputs are 0600 and contain no tokens or secrets. A failed source is
preserved as unknown, not silently suppressed.

## Verification

Automated tests:
`python -m pytest -q platform/workstation/tests/test_update_candidate_report.py`.

Real node smoke produced typed state:
`arch=updates_available`,
`mise=updates_available`,
`podman=no_eligible_containers`.

A subsequent full tracked-configuration smoke on the local node covered **19/19** independent mise configuration directories, with **52 scope-qualified outdated tool declarations** and 0 unchecked scopes. Results are declarations across directories, not 52 distinct products. The earlier root-only `mise=current` was misleading and is superseded. This smoke was read-only; no changes were applied to installed packages.

For first installation after mainline integration:

```sh
systemctl link /root/projects/ordivon/platform/workstation/systemd/ordivon-update-discovery.service
systemctl link /root/projects/ordivon/platform/workstation/systemd/ordivon-update-discovery.timer
systemctl daemon-reload
systemctl start ordivon-update-discovery.service
systemctl enable --now ordivon-update-discovery.timer
systemctl is-enabled ordivon-update-discovery.timer
systemctl list-timers --all ordivon-update-discovery.timer
```

The `service` invocation can take several minutes for registry and package
metadata. Interpret status using `systemctl show`, `journalctl -u` and the
current JSON; do not report success before first execution reaches exit zero.

## Exact source currentness (R4)

The report records `sourceRevisionBefore`, `sourceRevisionAfter`,
`sourceRevision`, and `sourceStanding` using the existing native Git CLI.
`stable` requires the same 40-character HEAD before and after the probes
**and a clean tracked worktree**. Unknown Git state, a changed HEAD, or dirty
tracked files cannot be presented as an exact stable source cut.
The optional fields extend schema v1 without replacing existing readers.

A consumer must also compare `sourceRevision` against the **current**
`refs/heads/main` before presenting candidate counts as current:
`stable` describes the historical execution, not whether a newer main
has since replaced pinned versions. The 52 mise entries in the 2026-10-18
report were real for its prior source cut, but may be stale after the later
toolchain pin refresh. Regenerate rather than guessing; retain the old
report as historical evidence.

## Native mise provider warnings

The current mise CLI can return exit code 0 and an empty JSON object while
emitting `Error getting latest version for python` when the official upstream
pyenv Git query times out. The discovery adapter now translates this known
provider failure to `mise_latest_lookup_failed` and `unknown`, not
`current`. Ordinary `mise version available` notices alone do not mask
successful tool queries. The report carries a categorical reason rather than
recording raw stderr (which could contain environment-specific addresses or
other private details). This does not repair VPN/proxy or upstream availability.

For a successfully decoded mise response, each candidate needs a nonblank
string `latest`. Invalid rows retain their tool, observed type and a typed
`issues[].reason` (`invalid_entry`, `missing_latest`, `null_latest`,
`invalid_latest_type`, or `blank_latest`). Valid sibling rows remain available;
`partial` denotes a mixture of valid and invalid evidence, not complete
coverage. A report with no valid rows and at least one issue is `unknown` with
explicit issues, not `current`. The existing discovery command and timer can
reobserve affected scopes; persistent malformed output needs provider diagnosis,
not package installation or an invented version.

## Windows read-only discovery source candidate (2026-10-24)

The native Windows candidate lives under `platform/workstation/windows/`.
`update_candidate_report.ps1` uses the official WinGet `upgrade`
**listing** command, plus Windows Update scheduler health, to produce a
private JSON report; it never invokes installation or reboot operations.
The parser recognizes the optional `Source` column and preserves package
ID, current version and available version in their proper fields. Its
actual PowerShell function is checked by an owner-native fixture.

`install_update_discovery.ps1` is a separate, explicitly admitted Windows
SYSTEM scheduled-task installer, not part of automatic repository CI or
release. Before registering a task, it must remove inherited write access
and reject unexpected explicit allow ACEs on the directory or payload.
Linux CI validates the source contract; it **does not** claim the SYSTEM
task is deployed or qualified on this Windows host. Such qualification
requires native Windows ACL and scheduled-task readback.

## Remaining frontier / risk tier

- GitHub Dependabot source config must be on the *remote default branch*
  and version updates enabled at GitHub; repository source alone is not proof
  any PR has actually been created.
- Windows app updates: the read-only WinGet discovery source candidate
  exists, but installation requires a native Windows qualification. Automatic
  upgrades are not authorized by discovery and need a separate release gate. Existing Windows Update
  tasks do not imply all applications are updated.
- Mise self-update on this node is package-manager controlled; `mise outdated`
  targets project tools and is not a substitute for an OS package upgrade.
- Production Runtime/Host/Network/Podman releases require exact source
  revision, tests, rollout fence and a rollback plan.
- Storage headroom and routine GC remain a separate user-managed concern.

The next rung for **automatic installation**, not just discovery, is an
isolated accepted release path for a named low-risk update family and a
verified rollback. Do not add a global root-level `pacman -Syu` cron job.


The Linux report also checks two operator-tool installations outside project locks:
`checks.globalCargoHack` reads the active, installed global mise request and
uses `mise outdated --global`; `checks.uvBrowserUse` resolves a stable PyPI
wheel for the actual uv tool interpreter without installing it or its dependencies.
Each reports `installed` when witnessed and `items[].current/latest` for a newer
candidate. An unavailable source is not “current”. In particular, `uv tool list
--outdated` may quietly return an empty list offline. Neither check updates the
tool, starts a browser, or schedules another job.
