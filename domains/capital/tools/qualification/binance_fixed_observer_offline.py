"""Local-only qualification: real Unix peer, sealed synthetic material, official SDK, no network."""

import array
import base64
import fcntl
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import requests
from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa

from ordivon_capital.trading import binance_observer_service as b


def seal(root, name, data):
    fd = os.memfd_create("fixture", os.MFD_ALLOW_SEALING)
    os.write(fd, data)
    # Linux UAPI also applies to standalone CPython builds lacking the symbolic exports.
    flags = 0x000F
    fcntl.fcntl(fd, getattr(fcntl, "F_ADD_SEALS", 1033), flags)
    assert fcntl.fcntl(fd, getattr(fcntl, "F_GET_SEALS", 1034)) & flags == flags
    (root / name).symlink_to(f"/proc/self/fd/{fd}")
    return fd


def incoming(uid, payload, ticket):
    r, w = socket.socketpair(type=socket.SOCK_SEQPACKET)
    pid = os.fork()
    if pid == 0:
        try:
            r.close()
            if os.geteuid() == 0:
                os.setgroups([])
                os.setgid(uid)
                os.setuid(uid)
            a, c = socket.socketpair(type=socket.SOCK_SEQPACKET)
            c.sendmsg(
                [payload], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [ticket]))]
            )
            w.sendmsg(
                [b"c"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [a.fileno()]))]
            )
            os._exit(0)
        except BaseException:
            os._exit(1)
    w.close()
    assert os.waitpid(pid, 0)[1] == 0
    with r:
        _, fds, _, _ = r.recvmsg(1, socket.CMSG_SPACE(4))
        recv = array.array("i")
        recv.frombytes(fds[0][2])
        return socket.socket(fileno=recv[0])


def main():
    key = ECC.generate(curve="Ed25519")
    uid = 65534 if os.geteuid() == 0 else os.geteuid()
    req = "a" * 32
    gen = "b" * 32
    release = "sha256:" + "c" * 64
    now = int(time.time())
    grant = {
        "kind": b.AUTH_KIND,
        "requestId": req,
        "peerUid": uid,
        "purpose": b.METHOD,
        "validFrom": now - 2,
        "validUntil": now + 90,
        "carrierGeneration": gen,
        "workerRelease": release,
    }
    calls = []
    blocked = []

    def audit(event, args):
        if event == "socket.connect":
            blocked.append(event)
            raise AssertionError("network disabled")

    sys.addaudithook(audit)
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        fds = [
            seal(root, n, data)
            for n, data in {
                "api_key": b"NEVER-A-REAL-BINANCE-KEY",
                "private.pem": key.export_key(format="PEM").encode(),
                "grant.json": json.dumps(grant).encode(),
                "generation": gen.encode(),
                "release": release.encode(),
            }.items()
        ]

        def offline(adapter, prepared, **kwargs):
            u = urlsplit(prepared.url)
            assert (
                prepared.method == "GET"
                and u.hostname == "fapi.binance.com"
                and u.path == "/fapi/v1/accountConfig"
            )
            assert prepared.headers["X-MBX-APIKEY"] == "NEVER-A-REAL-BINANCE-KEY"
            q0, sep, signature = u.query.rpartition("&signature=")
            assert sep
            params = dict(parse_qsl(u.query))
            eddsa.new(key.public_key(), "rfc8032").verify(
                q0.encode(), base64.b64decode(params["signature"])
            )
            calls.append((prepared.method, u.path))
            response = requests.Response()
            response.status_code = 200
            response.url = prepared.url
            response._content = b'{"canTrade":false,"feeTier":0,"ignored":"PRIVATE-SENTINEL"}'
            response.headers["Content-Type"] = "application/json"
            return response

        ticket, writer = os.pipe()
        os.write(writer, req.encode())
        os.close(writer)
        for obj, instance_id, expected, n in [
            ({"requestId": req, "url": "invalid"}, req, "REQUEST_OUT_OF_SCOPE", 0),
            ({"requestId": "0" * 32}, req, "PURPOSE_GRANT_MISMATCH", 0),
            ({"requestId": req}, "0" * 32, "SERVICE_REQUEST_MISMATCH", 0),
            ({"requestId": req}, req, "SIGNED_READ_CONFIRMED", 1),
            ({"requestId": req}, req, "ISSUER_TICKET_NOT_FRESH", 1),
        ]:
            with (
                incoming(uid, json.dumps(obj).encode(), ticket) as conn,
                patch.object(requests.adapters.HTTPAdapter, "send", offline),
            ):
                status = b.serve_one(
                    conn, root, root / "release", b._fixed_observer, instance_request_id=instance_id
                )
            assert status == b.receipt(expected), (status, expected, len(calls))
            assert len(calls) == n and not blocked
        # An expired manager-bound grant cannot spend or execute another operation.
        expired = root / "expired"
        expired.mkdir()
        fds.append(
            seal(
                expired,
                "grant.json",
                json.dumps(grant | {"validFrom": now - 100, "validUntil": now - 1}).encode(),
            )
        )
        (expired / "generation").symlink_to(root / "generation")
        with incoming(uid, json.dumps({"requestId": req}).encode(), ticket) as conn:
            status = b.serve_one(
                conn, expired, root / "release", b._fixed_observer, instance_request_id=req
            )
        assert status == b.receipt("PURPOSE_GRANT_NOT_CURRENT") and len(calls) == 1
        os.close(ticket)
        for fd in fds:
            os.close(fd)
    print(
        json.dumps(
            {
                "officialSignedGETsAgainstFixture": len(calls),
                "offlineSignatureVerified": True,
                "fixedProductionSignerUsed": True,
                "wrongServiceInstanceDenied": True,
                "realProviderCalls": 0,
                "networkConnectAttempts": len(blocked),
                "peerCredentialVerified": True,
                "spentTicketReplayRejected": True,
                "expiredDeniedBeforeEffect": True,
                "sealedSyntheticFiles": len(fds),
                "status": "QUALIFIED_OFFLINE_ONLY",
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
