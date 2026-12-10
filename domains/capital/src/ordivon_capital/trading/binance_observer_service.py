"""Single-purpose Finance observation worker for an already-authorized, connected Unix peer.

Never registers a listener, installs credentials, grants a caller permission, or retries a read.
Production activation requires an independently admitted native issuer and a verified worker image.
"""

from __future__ import annotations

import array
import fcntl
import json
import os
import re
import resource
import select
import socket
import stat
import struct
import subprocess
import time
from pathlib import Path

METHOD = "futures_account_configuration"
AUTH_KIND = "ordivon.finance.binance-read-lease.v1"
WRAPPER = "/opt/ordivon/source/domains/capital/scripts/capture-binance-usdm-private-r1"
RELEASE = Path("/usr/lib/ordivon/finance/observer-release")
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


def admit_observer_request(packet, grant, *, peer_uid, now, credential_generation, worker_release):
    """Grant and generation come only from service-manager material, never from the request."""
    if not 0 < len(packet) <= 128:
        return "REQUEST_OUT_OF_SCOPE"
    try:
        req = json.loads(packet, object_pairs_hook=unique)
    except UnicodeError, ValueError:
        return "REQUEST_OUT_OF_SCOPE"
    if (
        not isinstance(req, dict)
        or set(req) != {"requestId"}
        or not _hex(req["requestId"], "[0-9a-f]{32}")
    ):
        return "REQUEST_OUT_OF_SCOPE"
    if not isinstance(grant, dict) or set(grant) != {
        "kind",
        "requestId",
        "peerUid",
        "purpose",
        "validFrom",
        "validUntil",
        "carrierGeneration",
        "workerRelease",
    }:
        return "PURPOSE_GRANT_UNAVAILABLE"
    if (
        grant["kind"] != AUTH_KIND
        or grant["purpose"] != METHOD
        or req["requestId"] != grant["requestId"]
    ):
        return "PURPOSE_GRANT_MISMATCH"
    if type(grant["peerUid"]) is not int or peer_uid <= 0 or grant["peerUid"] != peer_uid:
        return "PEER_NOT_AUTHORIZED"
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
    # The verity image owns PATH, source, interpreter, SDK and wrapper. No caller environment,
    # targets or arguments pass to either the Network readiness check or the one signed read.
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": "/nonexistent",
        "CREDENTIALS_DIRECTORY": str(bound),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    try:
        # Keep raw bytes off the journal/disk and bound acquisition, not just JSON parsing.
        with os.fdopen(os.memfd_create("finance-status", os.MFD_CLOEXEC), "w+b") as output:
            p = subprocess.run(
                [WRAPPER, "--check-read-access"],
                cwd="/",
                env=env,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdout=output,
                timeout=25,
                check=False,
                preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (513, 513)),
            )
            output.seek(0)
            return project_observer_result(p.returncode, output.read(513))
    except OSError, subprocess.TimeoutExpired:
        return receipt("OBSERVER_DISPATCH_UNCONFIRMED")


def _bounded(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def _take_ticket(fd, request_id):
    # A dedicated PG issuer sends one already-filled anonymous pipe and closes its writer.
    # Duplicating the read descriptor cannot duplicate the token. No caller path is opened.
    if not stat.S_ISFIFO(os.fstat(fd).st_mode) or not os.readlink(f"/proc/self/fd/{fd}").startswith(
        "pipe:["
    ):
        return False
    if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY:
        return False
    poll = select.poll()
    poll.register(fd, select.POLLIN | select.POLLHUP)
    if not any(flags & select.POLLHUP for _, flags in poll.poll(0)):
        return False
    return os.read(fd, 129) == request_id.encode("ascii") and not os.read(fd, 1)


def serve_one(conn, bound, release_path, observe):
    """One authenticated connected request and one consumable issuer ticket; never listen or retry."""
    fds = []
    try:
        if (
            conn.family != socket.AF_UNIX
            or conn.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET
        ):
            raise ValueError
        uid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        conn.settimeout(2)
        packet, anc, flags, _ = conn.recvmsg(129, socket.CMSG_SPACE(8), socket.MSG_CMSG_CLOEXEC)
        malformed = False
        for level, kind, data in anc:
            if level != socket.SOL_SOCKET or kind != socket.SCM_RIGHTS:
                malformed = True
                continue
            cells = array.array("i")
            cells.frombytes(data)
            fds.extend(cells)
        if malformed or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC) or len(fds) != 1:
            return receipt("ISSUER_TICKET_UNAVAILABLE")
        grant = json.loads(_bounded(bound / "grant.json", 1024), object_pairs_hook=unique)
        reason = admit_observer_request(
            packet,
            grant,
            peer_uid=uid,
            now=int(time.time()),
            credential_generation=_bounded(bound / "generation", 33).decode().strip(),
            worker_release=_bounded(release_path, 72).decode().strip(),
        )
        if reason:
            return receipt(reason)
        if not _take_ticket(fds[0], grant["requestId"]):
            return receipt("ISSUER_TICKET_NOT_FRESH")
        return observe(bound)
    except OSError, KeyError, ValueError, TypeError:
        return receipt("OBSERVER_AUTHORITY_UNAVAILABLE")
    finally:
        for fd in fds:
            os.close(fd)


def _unit_bound():
    # The production entry never trusts a caller's credential-directory override.
    parts = Path("/proc/self/cgroup").read_text().strip().splitlines()
    units = {
        p
        for row in parts
        if row.startswith("0::")
        for p in row[3:].split("/")
        if re.fullmatch(r"ordivon-finance-binance-read@[A-Za-z0-9_.:\\\\-]{1,128}\.service", p)
    }
    if len(units) != 1:
        raise ValueError
    bound = Path("/run/credentials") / units.pop()
    if str(bound) != os.environ.get("CREDENTIALS_DIRECTORY"):
        raise ValueError
    return bound


def main():
    # fd 0 is an already-connected approved native caller, NOT caller-selected argv.
    try:
        bound = _unit_bound()
        with socket.socket(fileno=os.dup(0)) as conn:
            result = serve_one(conn, bound, RELEASE, _fixed_observer)
            conn.sendall(json.dumps(result, sort_keys=True).encode())
    except OSError, KeyError, ValueError, TypeError:
        return 3
    return 0 if result["standing"] == "SIGNED_READ_CONFIRMED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
