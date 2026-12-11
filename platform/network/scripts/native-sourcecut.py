#!/usr/bin/env python3
"""Pure Network SourceCut classifier; no installation, service or network effects.

Reuse Python stdlib, OS file identity and native systemctl.  This CLI only
projects MATCH, DRIFT or UNKNOWN; Go Task owns task ordering and systemd owns
runtime lifecycle.  A failed observation is NEVER installation permission.
"""
from __future__ import annotations

import argparse
from enum import Enum
import re
import shlex
import glob
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time


class Unknown(RuntimeError):
    """An observation was inconclusive, not proof of source drift."""


def accessible_parent(path: Path) -> None:
    """Allow a missing install directory while refusing symlinked parents."""
    probe = path.parent
    for _ in range(256):
        try:
            info = probe.lstat()
        except FileNotFoundError:
            pass  # First installation may legitimately create an owner tree.
        except OSError as exc:
            raise Unknown(f"installation ancestor unreadable: {exc}") from exc
        else:
            if not stat.S_ISDIR(info.st_mode):
                raise Unknown(f"installation ancestor is not a genuine directory: {probe}")
            if not os.access(probe, os.X_OK):
                raise Unknown(f"installation ancestor is inaccessible: {probe}")
        # Check *every* ancestor: an earlier symlink must not evade admission
        # merely because the immediate parent was a real directory.
        if probe.parent == probe:
            return
        probe = probe.parent
    raise Unknown("installation parent path has excessive depth")


def file_digest(path: Path, *, destination: bool) -> tuple[str, int] | None:
    # Even an existing regular file could be reached through a symlink in
    # an intermediate directory. Its absolute identity is not authorized.
    accessible_parent(path)
    try:
        before = path.lstat()
    except FileNotFoundError as exc:
        if destination:
            accessible_parent(path)
            return None
        raise Unknown(f"source does not exist: {path}") from exc
    except OSError as exc:
        raise Unknown(f"file observation failed: {path}: {exc}") from exc
    if not stat.S_ISREG(before.st_mode):
        raise Unknown(f"not a regular owned file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            held = os.fstat(stream.fileno())
            if not stat.S_ISREG(held.st_mode):
                raise Unknown(f"non-regular file opened: {path}")
            if (held.st_dev, held.st_ino) != (before.st_dev, before.st_ino):
                raise Unknown(f"file changed identity during admission: {path}")
            digest = hashlib.sha256()
            while data := stream.read(65536):
                digest.update(data)
            after = os.fstat(stream.fileno())
        current = path.lstat()
    except Unknown:
        raise
    except OSError as exc:
        raise Unknown(f"file read failed: {path}: {exc}") from exc
    baseline = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    for check in (held, after, current):
        got = (check.st_dev, check.st_ino, check.st_size, check.st_mtime_ns, check.st_ctime_ns)
        if got != baseline:
            raise Unknown(f"file mutated during admission: {path}")
    return digest.hexdigest(), stat.S_IMODE(current.st_mode)


def absent_state(path: Path) -> bool:
    accessible_parent(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise Unknown(f"cannot inspect retired path: {path}: {exc}") from exc
    if stat.S_ISREG(info.st_mode):
        return True
    raise Unknown(f"retired path has unknown owner/type: {path}")


def systemd(*args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(["systemctl", *args], capture_output=True,
                              text=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unknown(f"systemd query unavailable: {exc}") from exc
    output = proc.stdout.strip()
    if "\n" in output:
        raise Unknown("unexpected multiline systemd observation")
    return proc.returncode, output



def systemd_bus(*args: str) -> tuple[str, str]:
    """Observe the existing native systemd D-Bus owner, never invoke an action."""
    try:
        result = subprocess.run(
            ["busctl", "--system", *args], capture_output=True,
            text=True, check=False, timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unknown(f"systemd process observation unavailable: {exc}") from exc
    if result.returncode != 0:
        raise Unknown(f"systemd process observation failed: busctl exit={result.returncode}")
    try:
        fields = shlex.split(result.stdout.strip())
    except ValueError as exc:
        raise Unknown("malformed systemd process observation") from exc
    if len(fields) != 2:
        raise Unknown("unexpected systemd process observation")
    return fields[0], fields[1]


class ProcessGeneration(Enum):
    CURRENT = "current"
    STALE = "stale"
    MISSING_CONFIG = "missing_config"
    MISSING_UNIT = "missing_unit"
    INACTIVE = "inactive"
    FAILED = "failed"


class ProcessObservationIssue(Enum):
    TRANSITION_IN_PROGRESS = "transition_in_progress"
    MAINTENANCE = "maintenance"
    OBSERVATION_UNAVAILABLE = "observation_unavailable"
    UNRECOGNIZED_STATE = "unrecognized_state"
    INCONSISTENT_IDENTITY = "inconsistent_identity"
    OBSERVATION_CHANGED = "observation_changed"


class ProcessObservationError(Unknown):
    def __init__(self, issue: ProcessObservationIssue, unit: str, detail: str, next_action: str):
        self.issue = issue
        self.unit = unit
        self.next_action = next_action
        super().__init__(f"{issue.value}: {unit}: {detail}; next={next_action}")


def running_unit_stale(
    unit: str, path: str, expected_executable: str, expected_pre_config_args: str
) -> ProcessGeneration:
    """Conservative process birth-order witness, never an in-memory config digest.

    Caller binds an exact executable and argv invocation. These consumers
    use static sing-box run -c FILE units. Running process older
    than the installed file => a restart was lost or the file was changed.
    Inactive service has no loaded generation and can be started normally.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.@:-]+\.service", unit):
        raise Unknown("unit-process-file must select a native service")
    target = Path(path)
    executable = Path(expected_executable)
    if not target.is_absolute() or not executable.is_absolute():
        raise Unknown("unit-process-file config and executable must be absolute")
    try:
        expected_args = json.loads(expected_pre_config_args)
    except (TypeError, ValueError) as exc:
        raise Unknown("unit-process-file argv declaration is malformed") from exc
    if (not isinstance(expected_args, list) or not expected_args
        or not all(isinstance(arg, str) and arg for arg in expected_args)):
        raise Unknown("unit-process-file requires an exact nonempty argv contract")
    try:
        exe_before = executable.stat()
    except OSError as exc:
        raise Unknown(f"expected runtime executable unreadable: {exc}") from exc
    if not stat.S_ISREG(exe_before.st_mode):
        raise Unknown("expected runtime executable is not a regular file")
    identity = file_digest(target, destination=True)
    if identity is None:
        return ProcessGeneration.MISSING_CONFIG  # Known missing target: first installation.
    first = target.lstat()
    if not stat.S_ISREG(first.st_mode):
        raise Unknown("installed consumer file is not regular")
    try:
        kind, object_path = systemd_bus(
            "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
            "org.freedesktop.systemd1.Manager", "GetUnit", "s", unit,
        )
    except Unknown as original:
        # A crash after copying config but before installing the service
        # leaves a fully matching file with no loaded unit. Distinguish an
        # observed native "not-found" from a transport outage; never treat
        # a DBus error by itself as permission to install.
        try:
            rc, load_state = systemd(
                "show", unit, "--property=LoadState", "--value",
            )
        except Unknown as fallback:
            raise ProcessObservationError(
                ProcessObservationIssue.OBSERVATION_UNAVAILABLE, unit,
                f"{original}; load-state query: {fallback}",
                "inspect_native_systemd_connection") from fallback
        if rc == 0 and load_state == "not-found":
            return ProcessGeneration.MISSING_UNIT
        raise ProcessObservationError(
            ProcessObservationIssue.OBSERVATION_UNAVAILABLE, unit,
            f"{original}; load-state query exit={rc}",
            "inspect_native_systemd_connection") from original
    if kind != "o" or not re.fullmatch(r"/[A-Za-z0-9_./-]+", object_path):
        raise Unknown("untrusted systemd unit object identity")

    def read_property(interface: str, property_name: str, kind: str) -> str:
        got_kind, value = systemd_bus(
            "get-property", "org.freedesktop.systemd1", object_path,
            interface, property_name,
        )
        if got_kind != kind:
            raise Unknown(f"unexpected systemd {property_name} property type")
        return value

    def snapshot() -> tuple[str, int, int]:
        state = read_property("org.freedesktop.systemd1.Unit", "ActiveState", "s")
        pid = read_property("org.freedesktop.systemd1.Service", "MainPID", "u")
        born = read_property(
            "org.freedesktop.systemd1.Service", "ExecMainStartTimestamp", "t",
        )
        if not pid.isdecimal() or not born.isdecimal():
            raise Unknown("invalid systemd main process identity or epoch")
        return state, int(pid), int(born)

    def observed_snapshot() -> tuple[str, int, int]:
        try:
            return snapshot()
        except Unknown as exc:
            raise ProcessObservationError(
                ProcessObservationIssue.OBSERVATION_UNAVAILABLE, unit, str(exc),
                "inspect_native_systemd_connection") from exc

    before = observed_snapshot()
    state, pid, born_us = before
    if state == "maintenance":
        raise ProcessObservationError(
            ProcessObservationIssue.MAINTENANCE, unit,
            f"ActiveState={state}, MainPID={pid}", "inspect_native_maintenance_owner")
    if state in {"activating", "deactivating", "reloading", "refreshing"}:
        raise ProcessObservationError(
            ProcessObservationIssue.TRANSITION_IN_PROGRESS, unit,
            f"ActiveState={state}, MainPID={pid}", "reobserve_after_native_transition")
    if state not in {"active", "inactive", "failed"}:
        raise ProcessObservationError(
            ProcessObservationIssue.UNRECOGNIZED_STATE, unit,
            f"ActiveState={state}, MainPID={pid}", "inspect_native_unit_state")
    if state == "active":
        if pid <= 0 or born_us <= 0:
            raise ProcessObservationError(
                ProcessObservationIssue.INCONSISTENT_IDENTITY, unit,
                f"ActiveState={state}, MainPID={pid}, start_us={born_us}",
                "inspect_native_process_identity")
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\x00").split(b"\x00")
            actual_exe = Path(f"/proc/{pid}/exe").stat()
        except OSError as exc:
            raise Unknown(f"main process identity unreadable: {exc}") from exc
        required_argv = [
            os.fsencode(arg) for arg in [*expected_args, str(target)]
        ]
        if not cmdline or cmdline[1:] != required_argv:
            raise Unknown("systemd main process argv differs from declared config invocation")
        if ((actual_exe.st_dev, actual_exe.st_ino)
            != (exe_before.st_dev, exe_before.st_ino)):
            raise Unknown("running process executable differs from declared executable")
    elif pid != 0:
        raise ProcessObservationError(
            ProcessObservationIssue.INCONSISTENT_IDENTITY, unit,
            f"ActiveState={state}, MainPID={pid}", "inspect_native_process_identity")
    second = target.lstat()
    if ((first.st_dev, first.st_ino, first.st_size,
         first.st_mtime_ns, first.st_ctime_ns)
        != (second.st_dev, second.st_ino, second.st_size,
            second.st_mtime_ns, second.st_ctime_ns)):
        raise Unknown("installed config changed during process observation")
    if observed_snapshot() != before:
        raise ProcessObservationError(
            ProcessObservationIssue.OBSERVATION_CHANGED, unit,
            "main process generation changed during observation", "reobserve_current_generation")
    try:
        exe_after = executable.stat()
    except OSError as exc:
        raise Unknown(f"expected runtime executable became unreadable: {exc}") from exc
    if ((exe_before.st_dev, exe_before.st_ino, exe_before.st_mtime_ns)
        != (exe_after.st_dev, exe_after.st_ino, exe_after.st_mtime_ns)):
        raise Unknown("runtime executable identity changed during observation")
    if state in {"inactive", "failed"}:
        # Two stable native observations with MainPID=0 establish that
        # no main process is loaded. Reuse the existing scoped recovery
        # path; systemd still owns all activation and rate limits.
        return ProcessGeneration(state)
    file_change_ns = max(second.st_mtime_ns, second.st_ctime_ns)
    born_ns = born_us * 1000
    now = time.time_ns()
    if born_ns > now + 1_000_000_000 or file_change_ns > now + 1_000_000_000:
        raise Unknown("systemd or installed file timestamp is in the future")
    if abs(file_change_ns - born_ns) <= 1_000_000:
        raise Unknown("process creation and file change have ambiguous order")
    return ProcessGeneration.STALE if born_ns < file_change_ns else ProcessGeneration.CURRENT


def observe_process_generation(
    unit: str, path: str, executable: str, argv_contract: str
) -> ProcessGeneration:
    # Read-only reobservation for known transient native states; never retry
    # mutations, unknown identity, policy denial or maintenance.
    for attempt in range(3):
        try:
            return running_unit_stale(unit, path, executable, argv_contract)
        except ProcessObservationError as exc:
            if exc.issue not in {ProcessObservationIssue.TRANSITION_IN_PROGRESS,
                                 ProcessObservationIssue.OBSERVATION_CHANGED}:
                raise
            if attempt == 2:
                raise ProcessObservationError(
                    exc.issue, unit, f"{exc}; reobservations_exhausted=3",
                    "inspect_native_transition") from exc
            time.sleep(0.1)
    raise AssertionError("unreachable observation loop")


def classify(args: argparse.Namespace) -> str:
    drift = False
    missing_units: set[str] = set()
    mappings = list(args.file)
    installed_modes: dict[str, int] = {}
    for installed, octal in args.mode:
        if not Path(installed).is_absolute() or installed in installed_modes:
            raise Unknown(f"invalid or repeated installed mode path: {installed}")
        try:
            expected = int(octal, 8)
        except ValueError as exc:
            raise Unknown(f"invalid installed mode for {installed}") from exc
        if not 0 <= expected <= 0o7777:
            raise Unknown(f"out-of-range installed mode for {installed}")
        installed_modes[installed] = expected
    for pattern, target_dir in args.glob:
        if not target_dir.endswith("/"):
            raise Unknown("glob target must be a directory ending in /")
        if Path(pattern).is_symlink():
            raise Unknown(f"glob path is not owned: {pattern}")
        paths = sorted(glob.glob(pattern))
        if not paths:
            raise Unknown(f"source glob has no matches: {pattern}")
        for candidate in paths:
            mappings.append((candidate, target_dir + Path(candidate).name))
    if not any((args.file, args.glob, args.absent, args.unit_enabled,
                args.unit_loaded, args.unit_process_file)):
        raise Unknown("empty SourceCut admission is not evidence")
    targets = {dest for _, dest in mappings}
    if installed_modes.keys() - targets:
        raise Unknown("installed mode declaration without matching file SourceCut")
    for source, installed in mappings:
        if not Path(installed).is_absolute():
            raise Unknown(f"installed path must be absolute: {installed}")
        source_identity = file_digest(Path(source), destination=False)
        installed_identity = file_digest(Path(installed), destination=True)
        if installed_identity is None:
            drift = True
            if installed.startswith("/etc/systemd/system/"):
                missing_units.add(Path(installed).name)
        elif source_identity[0] != installed_identity[0] or (
            installed_identity[1] != installed_modes.get(installed, 0o644)
        ):
            drift = True
    for old in args.absent:
        if not Path(old).is_absolute():
            raise Unknown(f"retired path must be absolute: {old}")
        drift |= absent_state(Path(old))
    for unit, expected in args.unit_enabled:
        if unit in missing_units:
            drift = True
            continue
        rc, observed = systemd("is-enabled", unit)
        if observed == "masked" or observed == "masked-runtime":
            raise Unknown(f"unit masked by an independent owner: {unit}")
        known = {"enabled", "enabled-runtime", "disabled", "static", "indirect",
                 "alias", "linked", "linked-runtime", "not-found"}
        if observed not in known or rc not in (0, 1, 3, 4):
            raise Unknown(f"could not establish unit enablement: {unit}")
        if observed != expected:
            drift = True
    for unit in args.unit_loaded:
        if unit in missing_units:
            drift = True
            continue
        rc, observed = systemd("show", unit, "--property=NeedDaemonReload", "--value")
        if rc or observed not in {"no", "yes"}:
            raise Unknown(f"could not establish unit loaded state: {unit}")
        if observed == "yes":
            drift = True
    for unit, installed, executable, argv_contract in args.unit_process_file:
        generation = observe_process_generation(unit, installed, executable, argv_contract)
        if generation is not ProcessGeneration.CURRENT:
            print(f"PROCESS_GENERATION: {unit}: {generation.value}", file=sys.stderr)
            drift = True
    return "DRIFT" if drift else "MATCH"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", nargs=2, action="append", default=[],
                        metavar=("SOURCE", "INSTALLED"))
    parser.add_argument("--glob", nargs=2, action="append", default=[],
                        metavar=("SOURCE_GLOB", "INSTALLED_DIR"))
    parser.add_argument("--absent", action="append", default=[], metavar="RETIRED_FILE")
    parser.add_argument("--mode", nargs=2, action="append", default=[],
                        metavar=("INSTALLED_FILE", "OCTAL_MODE"))
    parser.add_argument("--unit-enabled", nargs=2, action="append", default=[],
                        metavar=("UNIT", "EXPECTED"))
    parser.add_argument("--unit-loaded", action="append", default=[], metavar="UNIT")
    parser.add_argument("--unit-process-file", nargs=4, action="append", default=[],
                        metavar=("UNIT", "INSTALLED_CONFIG", "EXECUTABLE", "ARGV_BEFORE_CONFIG"))
    args = parser.parse_args(argv)
    try:
        print(classify(args))
    except Unknown as exc:
        print(f"UNKNOWN: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
