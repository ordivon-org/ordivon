"""Single-purpose Finance observation worker for an already-authorized, connected Unix peer.

Never registers a listener, installs credentials, grants a caller permission, or retries a read.
Production activation requires an independently admitted native issuer and its protected, versioned release.
"""

from __future__ import annotations

import json
import os
import pwd
import re
import socket
import struct
import sys
import time
from pathlib import Path

METHOD = "futures_account_configuration"
AUTH_KIND = "ordivon.finance.binance-read-manager-permit.v2"
RELEASE = Path(sys.prefix).parent / "release-identity"
STANDINGS = frozenset(
    {
        "SIGNED_READ_CONFIRMED",
        "SIGNED_READ_RESPONSE_UNRECOGNIZED",
        "BOUND_OBSERVER_MATERIAL_UNAVAILABLE",
        "OFFICIAL_SDK_UNAVAILABLE",
        "OBSERVER_CLIENT_SETUP_FAILED",
        "SIGNED_REQUEST_UNAUTHORIZED",
        "SIGNED_REQUEST_FORBIDDEN",
        "SIGNED_READ_NETWORK_FAILED",
        "SIGNED_REQUEST_RATE_LIMITED",
        "SIGNED_REQUEST_REJECTED",
        "SIGNED_READ_PROVIDER_FAILED",
        "SIGNED_READ_NOT_CONFIRMED",
    }
)


def receipt(standing):
    return {"method": METHOD, "standing": standing, "externalFinancialWriteAttempted": False}


def unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("ambiguous")
        out[key] = value
    return out


def _hex(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def admit_observer_request(
    grant, *, peer_uid, issuer_uid, now, invocation_id, credential_generation, worker_release
):
    """The packet comes exclusively from the qualified service UID, not Gateway input."""
    if type(issuer_uid) is not int or issuer_uid <= 0 or peer_uid != issuer_uid:
        return "PEER_NOT_AUTHORIZED"
    if not isinstance(grant, dict) or set(grant) != {
        "kind",
        "requestId",
        "purpose",
        "validFrom",
        "validUntil",
        "carrierGeneration",
        "workerRelease",
        "invocationId",
    }:
        return "PURPOSE_GRANT_UNAVAILABLE"
    if (
        grant["kind"] != AUTH_KIND
        or grant["purpose"] != METHOD
        or not _hex(grant["requestId"], "[0-9a-f]{32}")
    ):
        return "PURPOSE_GRANT_MISMATCH"
    if not _hex(invocation_id, "[0-9a-f]{32}") or grant["invocationId"] != invocation_id:
        return "MANAGER_INVOCATION_MISMATCH"
    start, end = grant["validFrom"], grant["validUntil"]
    if (
        type(start) is not int
        or type(end) is not int
        or not (start <= now < end and end - start <= 120)
    ):
        return "PURPOSE_GRANT_NOT_CURRENT"
    if (
        not _hex(credential_generation, "[0-9a-f]{32}")
        or grant["carrierGeneration"] != credential_generation
    ):
        return "CARRIER_GENERATION_MISMATCH"
    if not _hex(worker_release, "sha256:[0-9a-f]{64}") or grant["workerRelease"] != worker_release:
        return "WORKER_RELEASE_MISMATCH"
    return None


def project_observer_result(exitcode, body):
    try:
        if len(body) > 512:
            raise ValueError
        item = json.loads(body, object_pairs_hook=unique)
        standing = item["standing"]
        if (
            standing not in STANDINGS
            or item != receipt(standing)
            or item["externalFinancialWriteAttempted"] is not False
            or exitcode != (0 if standing == "SIGNED_READ_CONFIRMED" else 3)
        ):
            raise ValueError
        return receipt(standing)
    except KeyError, TypeError, UnicodeError, ValueError:
        return receipt("OBSERVER_RESPONSE_UNQUALIFIED")


def _fixed_observer(bound):
    # This exact process, not a shell, Network Task or shared interpreter, owns signing.
    # The dedicated native issuer must first complete the credential-free Network checks and
    # authoritative account-read admission. No general route or older capture is called.
    from .binance_usdm_private_capture import _read_access_standing

    standing = _read_access_standing(bound)
    return receipt(
        standing
        if isinstance(standing, str) and standing in STANDINGS
        else "OBSERVER_RESPONSE_UNQUALIFIED"
    )


def _bounded(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def serve_one(conn, bound, release_path, *, issuer_uid, invocation_id):
    """One real manager connection, one authenticated issuer, one grant, no fallbacks or retry."""
    try:
        if (
            conn.family != socket.AF_UNIX
            or conn.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET
        ):
            raise ValueError
        uid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if type(issuer_uid) is not int or issuer_uid <= 0 or uid != issuer_uid:
            return receipt("PEER_NOT_AUTHORIZED")
        generation = _bounded(bound / "generation", 33).decode().strip()
        release = _bounded(release_path, 72).decode().strip()
        if (
            not _hex(generation, "[0-9a-f]{32}")
            or not _hex(invocation_id, "[0-9a-f]{32}")
            or not _hex(release, "sha256:[0-9a-f]{64}")
        ):
            raise ValueError
        conn.settimeout(12)
        conn.sendall(
            json.dumps(
                {
                    "invocationId": invocation_id,
                    "carrierGeneration": generation,
                    "workerRelease": release,
                },
                sort_keys=True,
            ).encode("ascii")
        )
        # No file descriptors or caller-supplied routes, executables, arguments or credential paths.
        data, _, flags, _ = conn.recvmsg(1025, 0)
        if flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC) or not (0 < len(data) <= 1024):
            return receipt("PURPOSE_GRANT_UNAVAILABLE")
        grant = json.loads(data, object_pairs_hook=unique)
        reason = admit_observer_request(
            grant,
            peer_uid=uid,
            issuer_uid=issuer_uid,
            now=int(time.time()),
            invocation_id=invocation_id,
            credential_generation=generation,
            worker_release=release,
        )
        return receipt(reason) if reason else _fixed_observer(bound)
    except OSError, KeyError, ValueError, TypeError:
        return receipt("OBSERVER_AUTHORITY_UNAVAILABLE")


def _unit_bound():
    # Accept=yes chooses the instance name; it is not the business request ID or INVOCATION_ID.
    parts = Path("/proc/self/cgroup").read_text().strip().splitlines()
    units = {
        p
        for row in parts
        if row.startswith("0::")
        for p in row[3:].split("/")
        if re.fullmatch(r"ordivon-finance-binance-read@[A-Za-z0-9_:.\\-]{1,200}\.service", p)
    }
    if len(units) != 1:
        raise ValueError
    bound = Path("/run/credentials") / units.pop()
    invocation_id = os.environ.get("INVOCATION_ID")
    if str(bound) != os.environ.get("CREDENTIALS_DIRECTORY") or not _hex(
        invocation_id, "[0-9a-f]{32}"
    ):
        raise ValueError
    return bound, invocation_id


def main():
    # fd 0 is an already-connected approved native caller, NOT caller-selected argv.
    try:
        bound, invocation_id = _unit_bound()
        issuer_uid = pwd.getpwnam("ordivon-finance-issuer").pw_uid
        with socket.socket(fileno=os.dup(0)) as conn:
            result = serve_one(
                conn, bound, RELEASE, issuer_uid=issuer_uid, invocation_id=invocation_id
            )
            conn.sendall(json.dumps(result, sort_keys=True).encode())
    except OSError, KeyError, ValueError, TypeError:
        return 3
    return 0 if result["standing"] == "SIGNED_READ_CONFIRMED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
