#!/usr/bin/env python3
"""Install only a bounded upstream-Gluetun recovery consumer onto native systemd.

Uses pre-existing native systemd timer, the single current Gluetun
instance, live Prometheus, and official authenticated VPN Settings. It does
not create a new WireGuard tunnel, daemon, proxy or source of credentials.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import fcntl
import json
import os
import re
import stat
from pathlib import Path
import subprocess
import sys

from native_generation import (EFFECT_LOCK, PENDING_PUT, SVC_NAME, TIMER_NAME, UNIT_DIR,
                               GenerationStore, atomic_file, digest, drain_recovery_service,
                               finish_publication, read_preimage, restore_release, resume_recovery_timer,
                               rollback_publication, write_publication)

from release_unit_evidence import (UNIT_PROPERTIES, require_calendar,
                                   require_command, require_loaded_identity)

SOURCE = Path(__file__).resolve().parent
DEST = Path("/usr/local/libexec/network-v2/gluetun-native")
SOURCE_SVC = SOURCE / "systemd" / SVC_NAME
INSTALLED_SVC = UNIT_DIR / SVC_NAME
SOURCE_TIMER = SOURCE / "systemd" / TIMER_NAME
INSTALLED_TIMER = UNIT_DIR / TIMER_NAME
FILES = (
    "native_profile.py",
    "observe_active.py",
    "active_observation.py",
    "quality_history.py",
    "historical_observation.py",
    "native_switch.py",
    "native_selection.py",
    "auth_profile.py",
    "config/exit-allowlist.json",
    "config/exit-selector.json",
    "config/recovery-hints.json",
)
EFFECT = str(DEST / "native_generation.py")
PUBLISH_UNIT = "network-v2-gluetun-native-publish"
OBSERVER_ENV_FILE = "/etc/network-v2/gluetun-native-observer.env"
MAINTENANCE_CONDITION = ["/usr/bin/systemctl", "is-enabled", "--quiet", "network-v2-gluetun-owned.target"]
PUBLICATION_CONDITION = ["/usr/bin/python3", EFFECT, "--recover-publication"]
LEGACY_ATTEMPT = Path("/run/network-v2-gluetun-native-switch-last-attempt")
PROC = Path("/proc")


def run(*args: str, timeout: int = 25) -> str:
    return subprocess.run(
        list(args), check=True, capture_output=True, text=True, timeout=timeout,
    ).stdout.strip()


def systemctl(*args: str) -> str:
    return run("/usr/bin/systemctl", *args)


def read_unit_property(unit: str, interface: str, prop: str) -> object:
    """Read an already-loaded unit through the native typed D-Bus interface."""
    service = "org.freedesktop.systemd1"
    base = ("/usr/bin/busctl", "--system", "--json=short")
    result = json.loads(run(*base, "call", service, "/org/freedesktop/systemd1",
                            service + ".Manager", "GetUnit", "s", unit))
    if (not isinstance(result, dict) or set(result) != {"type", "data"}
            or result["type"] != "o" or not isinstance(result["data"], list)
            or len(result["data"]) != 1 or not isinstance(result["data"][0], str)
            or not result["data"][0].startswith("/org/freedesktop/systemd1/unit/")):
        raise ValueError("No unique native loaded unit identity")
    return json.loads(run(*base, "get-property", service, result["data"][0],
                          service + "." + interface, prop))


def payload_file(root: Path, relative: str) -> Path:
    """Check the declared tree, not a byte-identical external symlink.

    This is a bounded readback precondition, not a concurrency or crash fence.
    The generation owner must pin and protect the directory during activation.
    """
    path = Path(relative)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError("Invalid native recovery relative path")
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Unexpected native recovery bundle root")
    current = root
    for part in path.parts[:-1]:
        current /= part
        if current.is_symlink() or not current.is_dir():
            raise ValueError(f"Native recovery directory mismatch: {relative}")
    current /= path.parts[-1]
    if current.is_symlink() or not current.is_file():
        raise ValueError(f"Native recovery file mismatch: {relative}")
    return current


def require_equal_bytes(source: Path, installed: Path) -> None:
    """No metadata-keyed comparison cache; read actual bytes on every call."""
    if source.is_symlink() or installed.is_symlink():
        raise ValueError("Native recovery source vs installed mismatch: symlink")
    if not source.is_file() or not installed.is_file() or source.read_bytes() != installed.read_bytes():
        raise ValueError(f"Native recovery source vs installed mismatch: {installed.name}")


def validate_source() -> dict[str, object]:
    content = SOURCE_SVC.read_text(encoding="utf-8")
    envfiles = [line.removeprefix("EnvironmentFile=") for line in content.splitlines() if line.startswith("EnvironmentFile=")]
    if envfiles != ["-" + OBSERVER_ENV_FILE]:
        raise ValueError("Unexpected native observer environment source")
    clause = f"ExecStartPost=/usr/bin/python3 {EFFECT} --recover"
    if content.splitlines().count(clause) != 1:
        raise ValueError("Native reconcile does not invoke exactly one official-switch consumer")
    conditions = [line.removeprefix("ExecCondition=") for line in content.splitlines()
                  if line.startswith("ExecCondition=")]
    if conditions != [" ".join(MAINTENANCE_CONDITION), " ".join(PUBLICATION_CONDITION)]:
        raise ValueError("Unexpected native recovery publication conditions")
    if "TimeoutStartSec=4min" not in content:
        raise ValueError("Native one-shot timeout cannot cover bounded recovery trial")
    if content.count("ExecStart=/usr/bin/systemctl start network-v2-gluetun-owned.service network-v2-gluetun-owned-adapter.service") != 1:
        raise ValueError("Original provider/adapter native start contract missing")
    calendar = SOURCE_TIMER.read_text(encoding="utf-8")
    if (SOURCE_TIMER.is_symlink() or
        calendar.count("OnCalendar=*-*-* *:*:00") != 1 or
        "RandomizedDelaySec=5s" not in calendar or
        "AccuracySec=5s" not in calendar or
        "Unit=" + SVC_NAME not in calendar):
        raise ValueError("Existing native timer has unexpected recovery cadence")
    for name in FILES:
        payload_file(SOURCE, name)
    # Source policy is also checked before production files are installed:
    # a bad geographic hint must never get as far as a real API action.
    import native_profile as profile
    import quality_history as history
    from datetime import datetime, timezone
    allow = set(profile.read_selector_policy()["selectedCountries"])
    history.source_trial_hints(datetime.now(timezone.utc), allow)
    # Do not create a second custom VPN, cron or scheduler.
    if any(word in content for word in ("podman run ", "wg-quick", "sleep ", "http://0.0.0.0")):
        raise ValueError("Native recovery wrongly owns physical tunneling")
    return {"standing": "NATIVE_BUNDLE_SOURCE_VALID", "nonsecretFileCount": len(FILES)}


def verify(*, dest: Path = DEST, verify_systemd: bool = True,
           staged_generation: str | None = None) -> dict[str, object]:
    validate_source()
    require_equal_bytes(SOURCE / "native_generation.py", dest / "native_generation.py")
    store = GenerationStore(dest)
    if staged_generation is None and os.path.lexists(store.publication):
        raise ValueError("Native release publication is unfinished")
    dest = (store.snapshot() if staged_generation is None
            else store.verify_generation(staged_generation))
    for relative in FILES:
        require_equal_bytes(payload_file(SOURCE, relative), payload_file(dest, relative))
    if verify_systemd:
        require_equal_bytes(SOURCE_SVC, INSTALLED_SVC)
        require_equal_bytes(SOURCE_TIMER, INSTALLED_TIMER)
        for unit, fragment in ((SVC_NAME, INSTALLED_SVC), (TIMER_NAME, INSTALLED_TIMER)):
            args = ["/usr/bin/systemctl", "show", unit, "--all"]
            for prop in UNIT_PROPERTIES:
                args.extend(("-p", prop))
            require_loaded_identity(run(*args), fragment)
        envfiles = read_unit_property(SVC_NAME, "Service", "EnvironmentFiles")
        if envfiles != {"type": "a(sb)", "data": [[OBSERVER_ENV_FILE, True]]}:
            raise ValueError("Loaded native observer environment source differs")
        import quality_history as history
        history.read_prometheus_port_file()
        conditions = read_unit_property(SVC_NAME, "Service", "ExecCondition")
        rows = conditions.get("data") if isinstance(conditions, dict) else None
        if not isinstance(rows, list) or len(rows) != 2:
            raise ValueError("Unexpected loaded recovery conditions")
        for row, argv in zip(rows, (MAINTENANCE_CONDITION, PUBLICATION_CONDITION), strict=True):
            require_command(conditions | {"data": [row]}, argv)
        require_command(read_unit_property(SVC_NAME, "Service", "ExecStartPost"),
                        ["/usr/bin/python3", EFFECT, "--recover"])
        require_calendar(read_unit_property(TIMER_NAME, "Timer", "TimersCalendar"),
                         "*-*-* *:*:00")
    return {"standing": "NATIVE_BUNDLE_INSTALLED_SOURCE_MATCH",
            "nonsecretFileCount": len(FILES),
            "loadedSystemd": verify_systemd,
            "loadedIdentityChecked": verify_systemd,
            "consumerExecutionProved": False}


def load_prepaused_receipt(path: Path) -> dict:
    """Read the operator's durable preimages and caller-fence assertion.

    Root ownership authorizes the assertion; it is not proof that an arbitrary
    privileged client cannot contact the API. Provider turnover is rechecked.
    """
    import native_profile as profile
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise ValueError("First-cut evidence must be a root-private regular file")
        raw = stream.read(1048577)
    if len(raw) > 1048576:
        raise ValueError("First-cut evidence exceeds size limit")
    receipt = profile._strict_json_mapping(raw.decode(), "prepaused provider cutoff")
    if (set(receipt) != {"version", "bootId", "fencedAtTicks", "oldProvider", "provider",
                         "legacyAdmissionsClosed", "lastAttemptSha256", "legacyUnits"}
            or type(receipt["version"]) is not int or receipt["version"] != 1
            or receipt["legacyAdmissionsClosed"] is not True
            or not isinstance(receipt["bootId"], str)
            or not re.fullmatch(r"[a-f0-9-]{36}", receipt["bootId"])
            or not isinstance(receipt["legacyUnits"], dict)
            or set(receipt["legacyUnits"]) != {SVC_NAME, TIMER_NAME}):
        raise ValueError("Invalid prepaused first-cut evidence")
    for key in ("oldProvider", "provider"):
        epoch = receipt[key]
        if (not isinstance(epoch, list) or len(epoch) != 3
                or any(type(value) is not int or value <= 0 for value in epoch)
                or epoch[0] < 2):
            raise ValueError("Invalid provider process epoch")
    before, current = receipt["oldProvider"], receipt["provider"]
    if (type(receipt["fencedAtTicks"]) is not int
            or not before[1] <= receipt["fencedAtTicks"] < current[1]):
        raise ValueError("Expected replacement provider after legacy admission closed")
    mark = receipt["lastAttemptSha256"]
    if mark is not None and (not isinstance(mark, str) or not re.fullmatch(r"[a-f0-9]{64}", mark)):
        raise ValueError("Invalid legacy last-attempt commitment")
    for unit, entry in receipt["legacyUnits"].items():
        if (not isinstance(entry, dict) or set(entry) != {"bytes", "mode", "uid", "gid"}
                or any(type(entry[k]) is not int or entry[k] < 0
                       for k in ("mode", "uid", "gid"))
                or entry["mode"] > 0o777):
            raise ValueError("Invalid first-cut unit preimage metadata")
        try:
            receipt["legacyUnits"][unit] = (
                base64.b64decode(entry["bytes"], validate=True), entry["mode"],
                entry["uid"], entry["gid"],
            )
        except (TypeError, ValueError, binascii.Error):
            raise ValueError("Invalid first-cut unit preimage") from None
    return receipt


def start_ticks(pid: int) -> int:
    fields = (PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[19])


def legacy_manual_visible() -> bool:
    # Detect known executable entrypoints, not arbitrary privileged API use.
    for proc in PROC.iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if not (proc / "comm").read_text().startswith("python"):
                continue
            argv = (proc / "cmdline").read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError):
            continue
        if any(arg.rsplit(b"/", 1)[-1] == b"native_switch.py" for arg in argv) and (
            b"--recover" in argv or (b"--internal-api" in argv and b"PUT" in argv)
        ):
            return True
    return False


def require_prepaused(receipt: dict, store: GenerationStore, *, initial: bool) -> None:
    if (run("/usr/bin/systemctl", "show", TIMER_NAME, "-p", "ActiveState", "--value") != "inactive"
            or run("/usr/bin/systemctl", "show", TIMER_NAME, "-p", "UnitFileState", "--value") != "enabled"
            or run("/usr/bin/systemctl", "show", SVC_NAME, "-p",
                   "ActiveState", "--value") not in ("inactive", "failed")):
        raise ValueError("Expect enabled but paused timer and drained legacy recovery")
    owned = {TIMER_NAME, SVC_NAME, "network-v2-gluetun-owned.service",
             "network-v2-gluetun-owned-adapter.service"}
    jobs = [line.split() for line in run("/usr/bin/systemctl", "list-jobs", "--no-legend",
                                         "--no-pager", "--plain").splitlines()]
    if (any(len(row) > 1 and row[1] in owned for row in jobs)
            or os.path.lexists(PENDING_PUT) or legacy_manual_visible()):
        raise ValueError("Legacy recovery admission or pending outcome is ambiguous")
    mark = None
    if os.path.lexists(LEGACY_ATTEMPT):
        fd = os.open(LEGACY_ATTEMPT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(stream.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_size > 512:
                raise ValueError("Legacy last-attempt identity is not qualified")
            mark = digest(stream.read(513))
    if mark != receipt["lastAttemptSha256"]:
        raise ValueError("Legacy recovery attempted after the operator cutoff")
    pid = int(run("/usr/bin/podman", "inspect", "network-v2-gluetun-owned-r1",
                  "--format", "{{.State.Pid}}"))
    if (pid < 2 or (PROC / "sys/kernel/random/boot_id").read_text().strip() != receipt["bootId"]
            or [pid, start_ticks(pid), (PROC / str(pid) / "ns/net").stat().st_ino]
            != receipt["provider"]):
        raise ValueError("Current native provider epoch differs from cutoff evidence")
    old_pid, old_ticks, _ = receipt["oldProvider"]
    try:
        if start_ticks(old_pid) == old_ticks:
            raise ValueError("Pre-fence provider process still exists")
    except (FileNotFoundError, ProcessLookupError):
        pass
    if initial:
        if os.path.lexists(store.root / "active") or os.path.lexists(store.root / "native_generation.py"):
            raise ValueError("Prepaused entry is for a first cut with no prior launcher or pointer")
        for unit, path in ((SVC_NAME, INSTALLED_SVC), (TIMER_NAME, INSTALLED_TIMER)):
            if read_preimage(path) != receipt["legacyUnits"][unit]:
                raise ValueError("Live legacy unit differs from durable cutoff preimage")


def install(*, prepaused: dict | None = None) -> dict[str, object]:
    if os.geteuid() != 0:
        raise ValueError("Native provider recovery installation requires root")
    validate_source()
    store = GenerationStore(DEST)
    assert store.root == DEST
    if prepaused is not None:
        require_prepaused(prepaused, store, initial=True)
    import quality_history as history
    history.read_prometheus_port_file()
    # An installed credential file is not enough: require the running
    # official upstream process to actually accept authenticated GET.
    run("/usr/bin/python3", str(SOURCE / "native_profile.py"), "--verify")
    preflight = json.loads(run("/usr/bin/python3",
                               str(SOURCE / "native_switch.py"), "--preflight", timeout=35))
    if preflight.get("standing") != "NATIVE_API_AUTHORIZED_READONLY":
        raise ValueError("Native Gluetun API is not loaded or source matched")
    before = run("/usr/bin/systemctl", "show",
                 "network-v2-gluetun-owned.service", "-p", "MainPID", "--value")
    if not before.isdigit() or int(before) < 2:
        raise ValueError("Provider main process not active")
    if (prepaused is None
            and run("/usr/bin/systemctl", "show", TIMER_NAME, "-p", "ActiveState", "--value") != "active"):
        raise ValueError("Existing native recovery timer is not already active")
    with store.lock(exclusive=True):
        # During migration the running timer may still point at the legacy flat
        # tree. Stop admission to that timer, then let its service drain.
        # Never stop the VPN provider, adapter, mobile service, or their tasks.
        if os.path.lexists(store.publication):
            raise ValueError("Previous native release publication is unfinished")
        store.setup()
        token = store.stage({name: payload_file(SOURCE, name).read_bytes() for name in FILES})
        launcher = DEST / "native_generation.py"
        pointer = store.root / "active"
        paths = (launcher, INSTALLED_SVC, INSTALLED_TIMER, pointer)
        preimages = {path: read_preimage(path) for path in paths}
        previous = preimages[pointer]
        if previous is not None:
            store.verify_generation(previous[0].decode("ascii").strip())
        elif os.path.lexists(PENDING_PUT):
            raise ValueError("Legacy recovery migration cannot preserve an unresolved write")
        if prepaused is None:
            write_publication(store, preimages.values())
        pause_requested = False
        changed = False
        effects_gate = contextlib.ExitStack()
        try:
            if prepaused is None:
                # systemd may stop the timer even if systemctl loses its reply.
                pause_requested = True
                run("/usr/bin/systemctl", "stop", TIMER_NAME, timeout=25)
            drain_recovery_service(systemctl)
            fd = os.open(EFFECT_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            effects_gate.callback(os.close, fd)
            # Serialize the first transition with any legacy manual caller
            # using the original native switch lock as well as the timer.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if previous is None and os.path.lexists(PENDING_PUT):
                raise ValueError("Legacy recovery did not drain to a known outcome")
            if prepaused is not None:
                require_prepaused(prepaused, store, initial=True)
            changed = True
            atomic_file(launcher, payload_file(SOURCE, "native_generation.py").read_bytes())
            atomic_file(INSTALLED_SVC, SOURCE_SVC.read_bytes())
            atomic_file(INSTALLED_TIMER, SOURCE_TIMER.read_bytes())
            if prepaused is None:
                store.activate(token)
            run("/usr/bin/systemctl", "daemon-reload", timeout=25)
            if prepaused is None and store.token() != token:
                raise ValueError("Native recovery pointer differs from staged generation")
            receipt = verify(staged_generation=token)
            after = run("/usr/bin/systemctl", "show",
                        "network-v2-gluetun-owned.service", "-p", "MainPID", "--value")
            if before != after:
                raise ValueError("Provider PID changed during source-only activation")
            if prepaused is not None:
                require_prepaused(prepaused, store, initial=False)
                if os.path.lexists(store.root / "active"):
                    raise ValueError("Prepaused staging must not admit a recovery writer")
            else:
                # A newly resumed tick may briefly lose the nonblocking launch
                # lock; it cannot use an unverified generation.
                run("/usr/bin/systemctl", "start", TIMER_NAME, timeout=25)
                if run("/usr/bin/systemctl", "show", TIMER_NAME, "-p",
                       "ActiveState", "--value") != "active":
                    raise ValueError("Recovery timer did not resume")
        except (OSError, ValueError, subprocess.SubprocessError):
            if changed:
                run("/usr/bin/systemctl", "stop", TIMER_NAME, timeout=25)
            if changed:
                restore_release(preimages, systemctl)
            # A flat legacy consumer may not know how to preserve a pending
            # PUT. Do not restore its timer if the outcome is still unknown.
            if pause_requested and (previous is not None or not os.path.lexists(PENDING_PUT)):
                resume_recovery_timer(systemctl)
            if prepaused is None:
                finish_publication(store)
            raise
        else:
            if prepaused is None:
                finish_publication(store)
        finally:
            effects_gate.close()
    receipt["generation"] = token
    return receipt | {
        "standing": ("PREPAUSED_NATIVE_TIMER_CONSUMER_INSTALLED_LOADED"
                     if prepaused is not None else "EXISTING_NATIVE_TIMER_CONSUMER_INSTALLED_LOADED"),
        "timerResumed": prepaused is None,
        "writerAdmitted": prepaused is None,
        "providerRestarted": False,
        "newTimerCreated": False,
        "newVpnSessionCreated": False,
    }


def install_supervised() -> dict[str, object]:
    if os.geteuid() != 0:
        raise ValueError("Native provider recovery installation requires root")
    # The manager retains responsibility for rollback if the install process dies.
    response = run(
        "/usr/bin/systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        "--unit", PUBLISH_UNIT, "--property=Type=exec", "--property=RuntimeMaxSec=8min",
        "--property=TimeoutStopSec=3min",
        "--property=ExecStopPost=/usr/bin/python3 -E -B -m native_generation --rollback-install",
        "--working-directory", str(SOURCE),
        "/usr/bin/python3", "-E", "-B", "-m", "native_bundle", "--install-worker",
        timeout=720,
    )
    return json.loads(response)


def main() -> int:
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--validate", action="store_true")
    options.add_argument("--verify", action="store_true")
    options.add_argument("--install", action="store_true")
    options.add_argument("--install-worker", action="store_true", help=argparse.SUPPRESS)
    options.add_argument("--install-prepaused", type=Path, metavar="ROOT_PRIVATE_RECEIPT")
    args = parser.parse_args()
    try:
        if args.validate:
            result = validate_source()
        elif args.install_prepaused:
            result = install(prepaused=load_prepaused_receipt(args.install_prepaused))
        elif args.install:
            result = install_supervised()
        elif args.install_worker:
            rollback_publication(GenerationStore(DEST))
            result = install()
        else:
            result = verify()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result = {"standing": "NATIVE_BUNDLE_UNKNOWN", "reasonClass": type(exc).__name__,
                  "effectConfirmed": False}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["standing"] != "NATIVE_BUNDLE_UNKNOWN" else 1


if __name__ == "__main__":
    sys.exit(main())
