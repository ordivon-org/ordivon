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
import time

from native_generation import GenerationStore, atomic_file, digest, directory_sync

from release_unit_evidence import (UNIT_PROPERTIES, require_calendar,
                                   require_command, require_loaded_identity)

SOURCE = Path(__file__).resolve().parent
DEST = Path("/usr/local/libexec/network-v2/gluetun-native")
SVC_NAME = "network-v2-gluetun-owned-reconcile.service"
SOURCE_SVC = SOURCE / "systemd" / SVC_NAME
INSTALLED_SVC = Path("/etc/systemd/system") / SVC_NAME
TIMER_NAME = "network-v2-gluetun-owned-reconcile.timer"
SOURCE_TIMER = SOURCE / "systemd" / TIMER_NAME
INSTALLED_TIMER = Path("/etc/systemd/system") / TIMER_NAME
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
PENDING_PUT = Path("/run/network-v2-gluetun-native-pending-put")
LEGACY_ATTEMPT = Path("/run/network-v2-gluetun-native-switch-last-attempt")
PROC = Path("/proc")
EFFECT_LOCK = Path("/run/network-v2-gluetun-native-switch.lock")


def run(*args: str, timeout: int = 25) -> str:
    return subprocess.run(
        list(args), check=True, capture_output=True, text=True, timeout=timeout,
    ).stdout.strip()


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
    clause = f"ExecStartPost=/usr/bin/python3 {EFFECT} --recover"
    if content.splitlines().count(clause) != 1:
        raise ValueError("Native reconcile does not invoke exactly one official-switch consumer")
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


def copy_payload(dest: Path = DEST) -> None:
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        raise ValueError("Unexpected native recovery bundle directory")
    for relative in FILES:
        path = dest / relative
        path.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
        subprocess.run(
            ["/usr/bin/install", "-m", "0644", str(SOURCE / relative), str(path)],
            check=True, capture_output=True, timeout=15,
        )


def verify(*, dest: Path = DEST, verify_systemd: bool = True,
           staged_generation: str | None = None) -> dict[str, object]:
    validate_source()
    if verify_systemd:
        require_equal_bytes(SOURCE / "native_generation.py", dest / "native_generation.py")
        store = GenerationStore(dest)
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


def read_preimage(path: Path) -> tuple[bytes, int, int, int] | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Unexpected native release preimage type")
        return stream.read(), stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid


def restore_preimage(path: Path, saved: tuple[bytes, int, int, int] | None) -> None:
    if saved is None:
        if os.path.lexists(path):
            path.unlink()
            directory_sync(path.parent)
        return
    data, mode, uid, gid = saved
    atomic_file(path, data, mode, owner=(uid, gid))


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
        store.setup()
        token = store.stage({name: payload_file(SOURCE, name).read_bytes() for name in FILES})
        launcher = DEST / "native_generation.py"
        pointer = store.root / "active"
        paths = (launcher, INSTALLED_SVC, INSTALLED_TIMER, pointer)
        preimages = {path: read_preimage(path) for path in paths}
        previous = preimages[pointer]
        if previous is not None:
            store.verify_generation(previous[0].decode("ascii").strip())
        elif PENDING_PUT.exists():
            raise ValueError("Legacy recovery migration cannot preserve an unresolved write")
        started = False
        paused = False
        changed = False
        effects_gate = contextlib.ExitStack()
        try:
            if prepaused is None:
                run("/usr/bin/systemctl", "stop", TIMER_NAME, timeout=25)
                paused = True
            until = time.monotonic() + 15
            while run("/usr/bin/systemctl", "show", SVC_NAME, "-p",
                      "ActiveState", "--value") not in ("inactive", "failed"):
                if time.monotonic() >= until:
                    raise ValueError("Recovery service has not drained")
                time.sleep(0.25)
            fd = os.open(EFFECT_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            effects_gate.callback(os.close, fd)
            # Serialize the first transition with any legacy manual caller
            # using the original native switch lock as well as the timer.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if previous is None and PENDING_PUT.exists():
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
            receipt = verify() if prepaused is None else verify(staged_generation=token)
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
                started = True
                if run("/usr/bin/systemctl", "show", TIMER_NAME, "-p",
                       "ActiveState", "--value") != "active":
                    raise ValueError("Recovery timer did not resume")
        except (OSError, ValueError, subprocess.SubprocessError):
            if started or changed:
                run("/usr/bin/systemctl", "stop", TIMER_NAME, timeout=25)
            if changed:
                for path, saved in preimages.items():
                    restore_preimage(path, saved)
                run("/usr/bin/systemctl", "daemon-reload", timeout=25)
            # A flat legacy consumer may not know how to preserve a pending
            # PUT. Do not restore its timer if the outcome is still unknown.
            if paused and (previous is not None or not PENDING_PUT.exists()):
                run("/usr/bin/systemctl", "start", TIMER_NAME, timeout=25)
            raise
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


def main() -> int:
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--validate", action="store_true")
    options.add_argument("--verify", action="store_true")
    options.add_argument("--install", action="store_true")
    options.add_argument("--install-prepaused", type=Path, metavar="ROOT_PRIVATE_RECEIPT")
    args = parser.parse_args()
    try:
        if args.validate:
            result = validate_source()
        elif args.install_prepaused:
            result = install(prepaused=load_prepaused_receipt(args.install_prepaused))
        elif args.install:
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
