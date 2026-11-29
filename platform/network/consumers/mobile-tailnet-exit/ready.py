#!/usr/bin/env python3
from __future__ import annotations

import json
import math
import os
import stat
import subprocess
import time
from pathlib import Path

UNIT = "network-v2-mobile-tailnet-exit.service"
CTR = "network-v2-gluetun-owned-r1"
RUNTIME = Path("/run/ordivon-mobile-surfshark-tailnet-r1")
SOCKET = RUNTIME / "tailscaled.sock"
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
    active = run("/usr/bin/systemctl", "is-active", "--quiet", UNIT).returncode == 0
    if not active:
        return emit("SERVICE_INACTIVE", serviceActive=False)

    provider = run("/usr/bin/podman", "inspect", "-f", "{{.State.Pid}}", CTR)
    try:
        provider_pid = (
            int(provider.stdout.strip()) if provider.returncode == 0 else None
        )
    except ValueError:
        provider_pid = None
    tailscaled_pid = read_pid(RUNTIME / "tailscaled.pid")
    provider_namespace = netns(provider_pid)
    namespace_match = provider_namespace is not None and provider_namespace == netns(tailscaled_pid)
    if not namespace_match:
        return emit(
            "NAMESPACE_MISMATCH",
            serviceActive=True,
            providerPidPresent=provider_pid is not None,
            tailscaledPidPresent=tailscaled_pid is not None,
            namespaceMatch=False,
        )

    status = run("/usr/bin/tailscale", f"--socket={SOCKET}", "status", "--json")
    prefs = run("/usr/bin/tailscale", f"--socket={SOCKET}", "debug", "prefs")
    if status.returncode != 0 or prefs.returncode != 0:
        return emit("TAILSCALE_UNAVAILABLE", serviceActive=True, namespaceMatch=True)
    try:
        status_value = json.loads(status.stdout)
        prefs_value = json.loads(prefs.stdout)
    except json.JSONDecodeError:
        return emit(
            "TAILSCALE_PROJECTION_INVALID", serviceActive=True, namespaceMatch=True
        )

    self_value = status_value.get("Self") or {}
    routes = set(prefs_value.get("AdvertiseRoutes") or [])
    advertised = {"0.0.0.0/0", "::/0"}.issubset(routes)
    online = (
        status_value.get("BackendState") == "Running"
        and self_value.get("Online") is True
    )
    approved = self_value.get("ExitNodeOption") is True
    peers = status_value.get("Peer")
    paths = []
    if isinstance(peers, dict):
        for peer in peers.values():
            if isinstance(peer, dict) and peer.get("OS") == "iOS" and peer.get("Active") is True:
                # Relay can name the home region even on an active direct connection.
                paths.append("DIRECT" if peer.get("CurAddr") else "UNKNOWN")
    generation = daemon_generation(tailscaled_pid)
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

    # Tailscale joins the Gluetun container namespace directly, not the
    # shared Browserless HTTP Carrier. Check the provider using its own
    # upstream healthcheck rather than requiring unrelated finance/model APIs.
    # Gluetun's healthcheck does not establish a real iOS client exit.
    try:
        health = run(
            "/usr/bin/podman", "exec", CTR, "/gluetun-entrypoint", "healthcheck",
            timeout=12,
        )
    except (OSError, subprocess.TimeoutExpired):
        return emit("PROVIDER_HEALTH_NOT_READY", **common)
    if health.returncode != 0:
        return emit("PROVIDER_HEALTH_NOT_READY", **common)
    return emit(
        "READY", providerHealth="NATIVE_OK",
        providerHealthMechanism="gluetun-healthcheck",
        clientPublicExit="NOT_EVALUATED", **common,
    )


if __name__ == "__main__":
    raise SystemExit(main())
