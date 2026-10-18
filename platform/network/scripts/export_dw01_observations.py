#!/usr/bin/env python3
"""Network-owned, read-only observations for the existing Security DW01 contract.

No credentials, provider requests, policy decisions, or VPN/host mutations.
The production entry point binds bytes to a pinned Git revision before parsing
and optionally probes exactly one literal loopback TCP listener.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

NETWORK_ROOT = Path(__file__).resolve().parents[1]
# Every admitted consumer/kind pair requires a source-owner review, not prefix trust.
CONSUMER_KINDS = {
    "model-provider": "ordivon.network-v2.model-provider-egress",
    "claude": "ordivon.network-v2.claude-egress",
}
_LOOPBACK = {"127.0.0.1", "::1"}
_TCP_PROTOCOLS = {"http", "mixed", "socks", "tcp"}
_REACHABILITY = {"REACHABLE", "UNREACHABLE", "UNKNOWN"}


def _digest(value: object) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _git(repo: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["/usr/bin/git", "-C", str(repo), *args],
        check=True, capture_output=True, timeout=8,
    )
    return result.stdout


def _source_authority(network_root: Path, consumer: str) -> tuple[dict[str, Any], str, str]:
    if consumer not in CONSUMER_KINDS:
        raise ValueError("unsupported consumer")
    if network_root.name != "network" or network_root.parent.name != "platform":
        raise ValueError("invalid network root")
    relative = f"platform/network/consumers/{consumer}/config/authority.json"
    source_path = network_root.parents[1] / relative
    if source_path.is_symlink() or not source_path.is_file():
        raise ValueError("Network source configuration missing or symlinked")
    # Read exactly once; do not use stat/check-then-read as an identity witness.
    raw = source_path.read_bytes()
    if not 0 < len(raw) <= 131072:
        raise ValueError("Network authority file size invalid")
    repo = network_root.parents[1]
    revision = _git(repo, "rev-parse", "HEAD").decode("ascii").strip()
    if len(revision) != 40 or any(ch not in "0123456789abcdef" for ch in revision):
        raise ValueError("invalid Git revision")
    # Pinned revision and exact bytes, not just a git-diff check or an arbitrary SHA.
    committed = _git(repo, "show", f"{revision}:{relative}")
    if raw != committed:
        raise ValueError("Network source bytes do not match pinned Git HEAD")
    authority = json.loads(raw)
    if not isinstance(authority, dict) or type(authority.get("schemaVersion")) is not int:
        raise ValueError("invalid Network authority identity")
    if authority["schemaVersion"] != 1 or authority.get("kind") != CONSUMER_KINDS[consumer]:
        raise ValueError("Network authority consumer identity mismatch")
    return authority, revision, relative


def probe_loopback(host: str, port: int) -> str:
    """One bounded no-payload TCP handshake in this process's network namespace."""
    if host not in _LOOPBACK or type(port) is not int or not 0 < port < 65536:
        raise ValueError("loopback TCP probe requires valid host and port")
    try:
        with socket.create_connection((host, port), timeout=0.75):
            return "REACHABLE"
    except ConnectionRefusedError:
        return "UNREACHABLE"
    except (TimeoutError, OSError):
        return "UNKNOWN"


def collect_network_dw01_input(
    *,
    consumer: str,
    case_ref: str,
    epoch_ref: str,
    probe: bool = False,
) -> dict[str, Any]:
    """Collect the actual scoped owner observation; does not accept claimed facts."""
    if not isinstance(case_ref, str) or not case_ref.strip():
        raise ValueError("invalid case_ref")
    if not isinstance(epoch_ref, str) or not epoch_ref.strip():
        raise ValueError("invalid epoch_ref")
    authority, revision, relative = _source_authority(NETWORK_ROOT, consumer)
    listen = authority.get("listen")
    if not isinstance(listen, dict):
        raise TypeError("Network consumer has no listener")
    host, port, protocol = listen.get("host"), listen.get("port"), listen.get("protocol")
    if host not in _LOOPBACK:
        raise ValueError("consumer listener must be literal loopback")
    if type(port) is not int or not 0 < port < 65536:
        raise ValueError("invalid listener port")
    if protocol not in _TCP_PROTOCOLS:
        raise ValueError("unsupported TCP protocol")
    if type(authority.get("directFallback")) is not bool:
        raise ValueError("missing boolean directFallback source policy")

    # Never hash/emit the full authority: it may contain guessable secret fields.
    projection_digest = _digest({
        "kind": authority["kind"],
        "listen": {"host": host, "port": port, "protocol": protocol},
        "directFallback": authority["directFallback"],
    })
    observed_at = datetime.now(timezone.utc).isoformat()
    standing = probe_loopback(host, port) if probe else "UNKNOWN"
    if standing not in _REACHABILITY:
        raise ValueError("invalid owner probe result")
    currentness = (
        "POINT_IN_TIME_OBSERVED" if probe and standing != "UNKNOWN"
        else "CURRENTNESS_UNKNOWN"
    )
    source_ref = f"git:ordivon:{revision}:{relative}"
    surface_id = f"{consumer}:loopback-listener"
    # A self-digest binds one owner assertion; it is not independent attestation.
    local_probe_ref = "network-owner-observation:" + _digest({
        "sourceRef": source_ref,
        "originScope": "linux-host-loopback",
        "listener": {"host": host, "port": port},
        "standing": standing,
        "observedAt": observed_at,
        "mode": "tcp-loopback" if probe else "no-probe",
    })

    def common(suffix: str) -> dict[str, Any]:
        return {
            "id": f"{consumer}:{suffix}",
            "ownerId": "platform/network",
            "sourceRef": source_ref,
            "sourceKind": "direct-owner-observation",
            "observedAt": observed_at,
            "currentnessStanding": "POINT_IN_TIME_OBSERVED",
            "evidenceRefs": [source_ref, projection_digest],
        }

    return {
        "caseRef": case_ref,
        "epochRef": epoch_ref,
        "subjectRef": f"network-consumer:{consumer}",
        "requiredIdentityDimensions": ["consumer", "source-config"],
        "expectedExposureSurfaces": [surface_id],
        "identityObservations": [
            {
                **common("identity"),
                "dimension": "consumer",
                "identityRef": {"scheme": "network-v2-consumer", "value": consumer},
            },
            {
                **common("config"),
                "dimension": "source-config",
                "identityRef": {"scheme": "allowlisted-network-projection-sha256",
                                "value": projection_digest},
            },
        ],
        "exposureObservations": [{
            **common("listener"),
            "currentnessStanding": currentness,
            "evidenceRefs": [source_ref, projection_digest, local_probe_ref],
            "surfaceId": surface_id,
            "endpointRef": f"tcp://{host}:{port}",
            "originScope": "linux-host-loopback",
            "transport": "tcp",
            "reachability": standing,
        }],
        "nonClaims": [
            "not-deployed-config-parity",
            "not-global-non-exposure",
            "not-internet-exposure",
            "not-service-readiness",
            "not-vpn-health",
            "not-authority-or-credential-proof",
            "not-security-admission",
            "self-digest-is-not-independent-attestation",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumer", choices=sorted(CONSUMER_KINDS), required=True)
    parser.add_argument("--case-ref", required=True)
    parser.add_argument("--epoch-ref", required=True)
    parser.add_argument("--probe-loopback", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = collect_network_dw01_input(
            consumer=args.consumer,
            case_ref=args.case_ref,
            epoch_ref=args.epoch_ref,
            probe=args.probe_loopback,
        )
    except (ValueError, TypeError, OSError, json.JSONDecodeError,
            subprocess.SubprocessError, UnicodeError) as exc:
        # Never print arbitrary config or subprocess output.
        raise SystemExit(f"Network DW01 observation unavailable: {type(exc).__name__}") from None
    rendered = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
