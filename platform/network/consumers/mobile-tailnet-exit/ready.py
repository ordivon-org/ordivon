#!/usr/bin/env python3
from __future__ import annotations

import json
import math
import os
import re
import socket
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

UNIT = "network-v2-mobile-tailnet-exit.service"
CTR = "network-v2-gluetun-owned-r1"
RUNTIME = Path("/run/ordivon-mobile-surfshark-tailnet-r1")
SOCKET = RUNTIME / "tailscaled.sock"
RESOLVER_SOURCE = Path("/etc/network-v2/mobile-tailnet-exit/resolv.conf")
RESOLVER_OWNER_UID = 0
RECEIPT_MAX_BYTES = 4096
RECEIPT_MAX_AGE = 90


def run(*args: str, timeout: int = 8) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, text=True, capture_output=True, timeout=timeout, check=False
    )


def emit(standing: str, **extra: object) -> int:
    value = {
        "schemaVersion": 1,
        "kind": "ordivon.network-v2.mobile-tailnet-exit-readiness",
        "standing": standing,
        "transportQuality": {"standing": "UNKNOWN", "activeIOSPaths": []},
        "clientPathSLO": {"standing": "UNKNOWN", "reason": "NO_CLIENT_RECEIPT"},
        **extra,
    }
    print(json.dumps(value, sort_keys=True, separators=(",", ":")))
    return 0 if standing == "READY" else 3


def read_pid(path: Path) -> int | None:
    try:
        value = int(path.read_text().strip())
    except (OSError, ValueError):
        return None
    return value if value > 1 and Path(f"/proc/{value}/ns/net").exists() else None


def netns(pid: int | None) -> str | None:
    if pid is None:
        return None
    try:
        return str(Path(f"/proc/{pid}/ns/net").readlink())
    except OSError:
        return None


def daemon_generation(pid: int | None) -> str | None:
    if pid is None:
        return None
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        # Fields after the parenthesized comm begin at field 3.
        after_comm = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2]
        start = after_comm.split()[19]
    except (OSError, IndexError):
        return None
    return f"{boot}:{pid}:{start}" if boot and start.isascii() and start.isdecimal() else None


def resolver_identity(path: Path) -> tuple[int, ...]:
    # This validates file custody, not the owner-selected DNS policy or DNS behavior.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as handle:
        metadata = os.fstat(handle.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != RESOLVER_OWNER_UID
                or metadata.st_mode & 0o022 or metadata.st_size == 0):
            raise ValueError("resolver must be a nonempty, root-owned regular file with safe mode")
        return (metadata.st_dev, metadata.st_ino, metadata.st_size,
                metadata.st_mtime_ns, metadata.st_ctime_ns)


def resolver_destination(pid: int) -> tuple[int, int] | None:
    # Follow even an absolute link inside the service's root and mount namespace,
    # not against the verifier's /etc or /run. The network namespace is untouched.
    observed = run("/usr/bin/nsenter", "--target", str(pid), "--mount", "--root", "--",
                   "/usr/bin/stat", "-Lc", "%d %i", "--", "/etc/resolv.conf", timeout=3)
    if observed.returncode:
        return None
    device, inode = (int(value) for value in observed.stdout.split())
    return device, inode


def resolver_binding(pid: int) -> tuple[int, ...] | None:
    try:
        expected = resolver_identity(RESOLVER_SOURCE)
        observed = resolver_destination(pid)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return expected if observed == expected[:2] else None


def verify_resolver_source() -> int:
    try:
        resolver_identity(RESOLVER_SOURCE)
    except FileNotFoundError:
        print("mobile resolver owner prerequisite: source missing", file=sys.stderr)
        return 2
    except (OSError, ValueError):
        print("mobile resolver owner prerequisite: source unsafe or unreadable", file=sys.stderr)
        return 2
    return 0


def same_systemd_cgroup(main_pid: int, daemon_pid: int) -> bool:
    main = Path(f"/proc/{main_pid}/cgroup").read_bytes()
    return bool(main) and main == Path(f"/proc/{daemon_pid}/cgroup").read_bytes()


def socket_owner() -> tuple[int, tuple[int, int]]:
    # Local Unix control socket only; confirm the process that answers independently
    # of the PID file. No network or Tailscale peer request is made here.
    before = SOCKET.lstat()
    if not stat.S_ISSOCK(before.st_mode):
        raise ValueError("not a socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(1)
        conn.connect(str(SOCKET))
        pid, _, _ = struct.unpack("3i", conn.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"),
        ))
    after = SOCKET.lstat()
    identity = (before.st_dev, before.st_ino)
    if identity != (after.st_dev, after.st_ino):
        raise ValueError("socket was replaced during ownership observation")
    return pid, identity


class Snapshot(NamedTuple):
    provider_id: str
    provider_generation: str
    daemon_pid: int
    daemon_generation: str
    daemon_namespace: str
    main_generation: str
    socket_identity: tuple[int, int]


def observe_service() -> Snapshot | str:
    try:
        unit = run("/usr/bin/systemctl", "show", "--property=ActiveState",
                   "--property=MainPID", UNIT)
        if unit.returncode:
            return "SNAPSHOT_UNAVAILABLE"
        properties = dict(line.split("=", 1) for line in unit.stdout.splitlines())
        if properties.get("ActiveState") in ("inactive", "failed"):
            return "SERVICE_INACTIVE"
        if properties.get("ActiveState") != "active":
            return "SNAPSHOT_UNAVAILABLE"
        main_pid = int(properties["MainPID"])
        provider = run("/usr/bin/podman", "container", "inspect", "--format",
                       "{{.ID}} {{.State.Pid}}", CTR)
        if provider.returncode:
            return "SNAPSHOT_UNAVAILABLE"
        container_id, pid_text = provider.stdout.split()
        if not re.fullmatch(r"[0-9a-f]{64}", container_id):
            return "SNAPSHOT_UNAVAILABLE"
        provider_pid = int(pid_text)
        daemon_pid = read_pid(RUNTIME / "tailscaled.pid")
        if min(main_pid, provider_pid) <= 1 or daemon_pid is None:
            return "SNAPSHOT_UNAVAILABLE"
        main_generation, provider_generation, generation = (
            daemon_generation(pid) for pid in (main_pid, provider_pid, daemon_pid)
        )
        if not main_generation or not provider_generation or not generation:
            return "SNAPSHOT_UNAVAILABLE"
        provider_ns, daemon_ns = netns(provider_pid), netns(daemon_pid)
        if not provider_ns or not daemon_ns:
            return "SNAPSHOT_UNAVAILABLE"
        if provider_ns != daemon_ns:
            return "NAMESPACE_MISMATCH"
        peer_pid, socket_identity = socket_owner()
        if peer_pid != daemon_pid or not same_systemd_cgroup(main_pid, daemon_pid):
            return "SNAPSHOT_UNAVAILABLE"
        return Snapshot(container_id, provider_generation, daemon_pid, generation,
                        daemon_ns, main_generation, socket_identity)
    except (OSError, subprocess.TimeoutExpired, KeyError, ValueError):
        return "SNAPSHOT_UNAVAILABLE"


def receipt_observation(scope: str, status: dict, namespace: str | None,
                        generation: str | None, now: float) -> dict:
    """Project one receipt owned by the service's local runtime directory."""
    unknown = {"standing": "UNKNOWN", "reason": "NO_VALID_RECEIPT"}
    own = status.get("Self")
    peers = status.get("Peer")
    own_id = own.get("ID") if isinstance(own, dict) else None
    if not (own_id and namespace and generation and isinstance(peers, dict)):
        return unknown
    try:
        owner = RUNTIME.stat(follow_symlinks=False)
        if not stat.S_ISDIR(owner.st_mode) or owner.st_mode & 0o022:
            return unknown
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(RUNTIME / f"{scope}.json", flags), "rb") as handle:
            metadata = os.fstat(handle.fileno())
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != owner.st_uid
                    or metadata.st_mode & 0o022):
                return unknown
            raw = handle.read(RECEIPT_MAX_BYTES + 1)
        receipt = json.loads(raw) if len(raw) <= RECEIPT_MAX_BYTES else None
        if not isinstance(receipt, dict):
            return unknown
        stamp, subject = receipt.get("observedAt"), receipt.get("peerId")
        if (receipt.get("scope") != scope or receipt.get("exitNodeId") != own_id
                or receipt.get("providerNamespace") != namespace
                or receipt.get("daemonGeneration") != generation
                or type(stamp) not in (int, float) or not math.isfinite(stamp)
                or not 0 <= now - stamp <= RECEIPT_MAX_AGE
                or not isinstance(subject, str) or not subject
                or not any(isinstance(peer, dict) and peer.get("ID") == subject
                           and peer.get("OS") == "iOS" for peer in peers.values())
                or type(receipt.get("compliant")) is not bool):
            return unknown
        return {"standing": "PASS" if receipt["compliant"] else "FAIL",
                "peerId": subject, "observedAt": stamp}
    except (OSError, ValueError, OverflowError):
        return unknown


def main() -> int:
    snapshot = observe_service()
    if isinstance(snapshot, str):
        if snapshot == "SERVICE_INACTIVE":
            return emit(snapshot, serviceActive=False)
        if snapshot == "NAMESPACE_MISMATCH":
            return emit(snapshot, serviceActive=True, namespaceMatch=False)
        return emit(snapshot)

    try:
        status = run("/usr/bin/tailscale", f"--socket={SOCKET}", "status", "--json")
        prefs = run("/usr/bin/tailscale", f"--socket={SOCKET}", "debug", "prefs")
    except (OSError, subprocess.TimeoutExpired):
        return emit("TAILSCALE_UNAVAILABLE")
    if status.returncode or prefs.returncode:
        return emit("TAILSCALE_UNAVAILABLE")
    try:
        status_value = json.loads(status.stdout)
        prefs_value = json.loads(prefs.stdout)
    except json.JSONDecodeError:
        return emit("TAILSCALE_PROJECTION_INVALID")
    if not isinstance(status_value, dict) or not isinstance(prefs_value, dict):
        return emit("TAILSCALE_PROJECTION_INVALID")
    self_value = status_value.get("Self")
    routes_value = prefs_value.get("AdvertiseRoutes")
    if ((self_value is not None and not isinstance(self_value, dict))
            or (routes_value is not None and (not isinstance(routes_value, list)
                or not all(isinstance(route, str) for route in routes_value)))):
        return emit("TAILSCALE_PROJECTION_INVALID")

    self_value = self_value or {}
    routes = set(routes_value or [])
    advertised = {"0.0.0.0/0", "::/0"}.issubset(routes)
    online = (
        status_value.get("BackendState") == "Running"
        and self_value.get("Online") is True
    )
    approved = self_value.get("ExitNodeOption") is True
    health_ok = False
    if online and advertised and approved:
        resolver = resolver_binding(snapshot.daemon_pid)
        if resolver is None:
            return emit("RESOLVER_UNVERIFIED", resolverBinding="UNKNOWN")
        # Use the full observed ID, never the reusable provider name.
        # Native health does not prove a real device's public route.
        try:
            health = run("/usr/bin/podman", "exec", snapshot.provider_id,
                         "/gluetun-entrypoint", "healthcheck", timeout=12)
            health_ok = health.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
        if resolver_binding(snapshot.daemon_pid) != resolver:
            return emit("SNAPSHOT_STALE")
    if observe_service() != snapshot:
        return emit("SNAPSHOT_STALE")

    peers = status_value.get("Peer")
    paths = []
    if isinstance(peers, dict):
        for peer in peers.values():
            if isinstance(peer, dict) and peer.get("OS") == "iOS" and peer.get("Active") is True:
                # Relay can name the home region even on an active direct connection.
                paths.append("DIRECT" if peer.get("CurAddr") else "UNKNOWN")
    generation = snapshot.daemon_generation
    provider_namespace = snapshot.daemon_namespace
    now = time.time()
    transport = receipt_observation(
        "transport-quality", status_value, provider_namespace, generation, now,
    )
    common = {
        "transportQuality": {**transport, "activeIOSPaths": sorted(paths)},
        "clientPathSLO": receipt_observation(
            "client-path-slo", status_value, provider_namespace, generation, now,
        ),
        "serviceActive": True,
        "namespaceMatch": True,
        "backendState": status_value.get("BackendState"),
        "online": online,
        "advertisedExitRoutes": advertised,
        "adminApprovedExitNode": approved,
        "hostname": self_value.get("HostName"),
    }
    if not online:
        return emit("TAILSCALE_NOT_RUNNING", **common)
    if not advertised:
        return emit("EXIT_ROUTES_NOT_ADVERTISED", **common)
    if not approved:
        return emit("ADVERTISED_PENDING_ADMIN_APPROVAL", **common)

    if not health_ok:
        return emit("PROVIDER_HEALTH_NOT_READY", **common)
    return emit(
        "READY", providerHealth="NATIVE_OK",
        providerHealthMechanism="gluetun-healthcheck", resolverBinding="MATCH",
        clientPublicExit="NOT_EVALUATED", **common,
    )


if __name__ == "__main__":
    raise SystemExit(
        verify_resolver_source() if sys.argv[1:] == ["--verify-resolver-source"] else main()
    )
