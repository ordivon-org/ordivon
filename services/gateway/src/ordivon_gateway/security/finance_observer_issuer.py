"""Issuer for one original HTTP request; no daemon, private key, ticket store, or automatic retry."""

from __future__ import annotations

import asyncio
import grp
import hashlib
import json
import os
import pwd
import re
import select
import socket
import stat
import struct
import time
from pathlib import Path

from .finance_observer_prepare import authorize_finance_read_binding

CONFIG = Path("/etc/ordivon/gateway/finance-observer.json")
BRIDGE = Path("/run/ordivon-finance-bridge")
LAUNCHER = "/usr/local/bin/ordivon-finance-observer-issuer"
ACTION = "finance.binance.read_account_configuration"
METHOD = "futures_account_configuration"
PENDING = "READ_NOT_CONFIRMED"


def result(standing):
    return {"method": METHOD, "standing": standing, "externalFinancialWriteAttempted": False}


def shape(val, rx):
    return isinstance(val, str) and re.fullmatch(rx, val) is not None


def unique(t):
    d = dict(t)
    if len(d) != len(t):
        raise ValueError
    return d


def read_config():
    for p in (CONFIG, *CONFIG.parents):
        st = p.lstat()
        if st.st_uid != 0 or st.st_mode & 0o022 or stat.S_ISLNK(st.st_mode):
            raise ValueError
    if not stat.S_ISREG(CONFIG.stat().st_mode) or CONFIG.stat().st_size > 2048:
        raise ValueError
    cfg = json.loads(CONFIG.read_bytes(), object_pairs_hook=unique)
    patterns = {
        "requestId": "[a-f0-9]{32}",
        "carrierGeneration": "[a-f0-9]{32}",
        "workerRelease": "sha256:[a-f0-9]{64}",
        "issuerDigest": "sha256:[a-f0-9]{64}",
        "workspaceId": "ws-[A-Za-z0-9_-]{1,100}",
    }
    if (
        not isinstance(cfg, dict)
        or set(cfg) != set(patterns)
        or not all(shape(cfg[k], v) for k, v in patterns.items())
    ):
        raise ValueError
    return cfg


def _recv(s):
    data, _, flags, _ = s.recvmsg(1025, 0)
    if not (0 < len(data) <= 1024) or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
        raise ValueError
    return json.loads(data, object_pairs_hook=unique)


def _native_attempt(pid):
    text = Path(f"/proc/{pid}/cgroup").read_text()
    ids = {
        x
        for row in text.splitlines()
        if row.startswith("0::")
        for p in row[3:].split("/")
        for x in re.findall(
            r"^ordivon-pg-(attempt-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\.service$", p
        )
    }
    if len(ids) != 1:
        raise ValueError
    return ids.pop()


def _qualifies(view, admitted, binding, cfg, attempt):
    if (
        not isinstance(view, dict)
        or view.get("attemptsTruncated") is not False
        or view.get("eventsTruncated") is not False
    ):
        return False
    j = view.get("job", {})
    a = view.get("attempts", [])
    e = view.get("episodes", {})
    return (
        j.get("jobId") == admitted["jobId"]
        and j.get("operationDigest") == admitted["operationDigest"]
        and j.get("clientRequestId") == binding.client_request_id
        and j.get("workspaceId") == cfg["workspaceId"]
        and j.get("desiredState") == "run"
        and len(a) == 1
        and a[0].get("attemptId") == attempt
        and a[0].get("attemptNumber") == 1
        and a[0].get("state") in ("starting", "running")
        and a[0].get("terminationIntent") == "natural"
        and a[0].get("reservationState") == "active"
        and e.get("dispatches") == 1
        and e.get("duplicateDispatches") == 0
        and e.get("stopRequests") == 0
        and any(
            x.get("eventType") == "DISPATCH_ISSUED"
            and x.get("reasonCode") == "AT_MOST_ONCE_BOUNDARY_COMMITTED"
            and x.get("attemptId") == attempt
            for x in view.get("timeline", [])
        )
    )


async def _current_purpose_second(binding, pep, ctx):
    """A boolean PDP observation carries no expiry. Never extend its one-second permit window."""
    start = int(time.time())
    await binding.require_current(pep, ctx)
    end = int(time.time())
    if end == start:
        return end
    if end < start:
        return None
    # The first ALLOW may already have expired. Observe the same purpose again;
    # this has no dispatch, manager connection, permit write or provider effect.
    await binding.require_current(pep, ctx)
    return end if int(time.time()) == end else None


async def _prior(caller, admitted, binding, cfg):
    no_receipt = result("REQUEST_ALREADY_SETTLED_NO_NEW_READ")
    view = await caller.call_tool(
        "runtime.linux", "job.get", {"jobId": admitted["jobId"], "eventLimit": 64}
    )
    job = view.get("job", {})
    attempts = view.get("attempts", [])
    if (
        job.get("jobId") != admitted["jobId"]
        or job.get("operationDigest") != admitted["operationDigest"]
        or job.get("clientRequestId") != binding.client_request_id
        or job.get("workspaceId") != cfg["workspaceId"]
        or view.get("attemptsTruncated") is not False
        or len(attempts) != 1
        or attempts[0].get("attemptNumber") != 1
    ):
        return no_receipt
    attempt = attempts[0].get("attemptId")
    files = [
        f
        for f in admitted.get("artifacts", [])
        if f.get("kind") == "stdout"
        and f.get("attemptId") == attempt
        and f.get("truncated") is False
        and 0 < f.get("retainedBytes", 0) <= 512
    ]
    if len(files) != 1:
        return no_receipt
    f = files[0]
    raw = await caller.call_tool(
        "runtime.linux",
        "artifact.read",
        {"jobId": admitted["jobId"], "artifactId": f["artifactId"], "offset": 0, "maxBytes": 512},
    )
    content = raw.get("content")
    if (
        not isinstance(content, str)
        or raw.get("eof") is not True
        or raw.get("jobId") != admitted["jobId"]
        or raw.get("artifactId") != f["artifactId"]
        or raw.get("digest") != f["digest"]
        or len(content.encode()) != f["retainedBytes"]
        or "sha256:" + hashlib.sha256(content.encode()).hexdigest() != f["digest"]
    ):
        return no_receipt
    try:
        receipt = json.loads(content, object_pairs_hook=unique)
    except ValueError:
        return no_receipt
    if (
        receipt == result("SIGNED_READ_CONFIRMED")
        and receipt.get("externalFinancialWriteAttempted") is False
    ):
        return result("PRIOR_SIGNED_READ_CONFIRMED_NO_NEW_READ")
    return no_receipt


async def observe_once(caller, pep, ctx):
    cfg = read_config()
    binding = await authorize_finance_read_binding(
        pep,
        ctx,
        request_id=cfg["requestId"],
        carrier_generation=cfg["carrierGeneration"],
        worker_release=cfg["workerRelease"],
    )
    key = binding.client_request_id.rsplit(":", 1)[-1]
    path = BRIDGE / (key + ".sock")
    if not shape(key, "[a-f0-9]{64}"):
        raise ValueError
    st = BRIDGE.lstat()
    if (
        not stat.S_ISDIR(st.st_mode)
        or st.st_uid != 0
        or st.st_gid != grp.getgrnam("ordivon-finance-link").gr_gid
        or stat.S_IMODE(st.st_mode) != 0o3770
    ):
        raise ValueError
    issuer = pwd.getpwnam("ordivon-finance-issuer").pw_uid
    if issuer <= 0:
        raise ValueError
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        # If an original handler is active do not replace its rendezvous or submit another action.
        try:
            listener.bind(str(path))
        except OSError:
            return result("ISSUER_RENDEZVOUS_UNAVAILABLE")
        initial = path.lstat()
        try:
            path.chmod(0o660)
            listener.listen(1)
            listener.setblocking(False)
            execution = {
                "workspaceId": cfg["workspaceId"],
                "executionProfile": "trusted_local",
                "executable": LAUNCHER,
                "args": [key, binding.proposal_cut_digest],
                "cwdRelative": ".",
                "timeoutMs": 110000,
                "stdoutLimitBytes": 512,
                "stderrLimitBytes": 512,
                "hostDependencies": [{"path": LAUNCHER, "expectedDigest": cfg["issuerDigest"]}],
            }
            admitted = await caller.call_tool(
                "runtime.linux",
                "workspace.exec",
                {"clientRequestId": binding.client_request_id, "execution": execution, "waitMs": 1},
            )
            if (
                not isinstance(admitted, dict)
                or not shape(admitted.get("jobId"), "job-[a-z0-9-]{36}")
                or not shape(admitted.get("operationDigest"), "sha256:[a-f0-9]{64}")
            ):
                return result("NATIVE_ADMISSION_UNCONFIRMED")
            if admitted.get("executionTerminal") is True:
                return await _prior(caller, admitted, binding, cfg)
            sock, _ = await asyncio.wait_for(asyncio.get_running_loop().sock_accept(listener), 65)
            with sock:
                sock.settimeout(70)
                pid, uid, _ = struct.unpack(
                    "3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                )
                if uid != issuer or pid <= 0:
                    return result("ISSUER_PEER_UNQUALIFIED")
                try:
                    fd = os.pidfd_open(pid)
                except ProcessLookupError:
                    return result("ISSUER_PEER_GONE")
                try:
                    attempt = _native_attempt(pid)
                    hello = await asyncio.to_thread(_recv, sock)
                    if (
                        isinstance(hello, dict)
                        and set(hello) == {"routeStanding"}
                        and hello["routeStanding"]
                        in ("NETWORK_ROUTE_BINDING_UNAVAILABLE", "NETWORK_ROUTE_NOT_READY")
                    ):
                        view = await caller.call_tool(
                            "runtime.linux",
                            "job.get",
                            {"jobId": admitted["jobId"], "eventLimit": 64},
                        )
                        if not _qualifies(view, admitted, binding, cfg, attempt):
                            return result("NATIVE_DISPATCH_UNCONFIRMED")
                        sock.sendall(b'{"ack":"route-denial"}')
                        return result(hello["routeStanding"])
                    if (
                        not isinstance(hello, dict)
                        or set(hello)
                        != {"proposalCut", "invocationId", "carrierGeneration", "workerRelease"}
                        or not shape(hello.get("invocationId"), "[a-f0-9]{32}")
                        or (
                            hello["proposalCut"],
                            hello["carrierGeneration"],
                            hello["workerRelease"],
                        )
                        != (
                            binding.proposal_cut_digest,
                            binding.carrier_generation,
                            binding.worker_release,
                        )
                    ):
                        return result("WORKER_CUT_MISMATCH")
                    view = await caller.call_tool(
                        "runtime.linux", "job.get", {"jobId": admitted["jobId"], "eventLimit": 64}
                    )
                    if not _qualifies(view, admitted, binding, cfg, attempt):
                        return result("NATIVE_DISPATCH_UNCONFIRMED")
                    checked_second = await _current_purpose_second(binding, pep, ctx)
                    # Stay within the wall-clock second in which fresh permission was evaluated.
                    if _native_attempt(pid) != attempt or select.select([fd], [], [], 0)[0]:
                        return result("ISSUER_PEER_UNQUALIFIED")
                    now = int(time.time())
                    if now != checked_second:
                        return result("PURPOSE_WINDOW_ELAPSED")
                    permit = {
                        "kind": "ordivon.finance.binance-read-manager-permit.v2",
                        "requestId": binding.request_id,
                        "purpose": METHOD,
                        "validFrom": now,
                        "validUntil": now + 1,
                        "carrierGeneration": binding.carrier_generation,
                        "workerRelease": binding.worker_release,
                        "invocationId": hello["invocationId"],
                    }
                    sock.sendall(json.dumps(permit, separators=(",", ":")).encode("ascii"))
                    # Never reconnect, recover a sender from job.get, or replay after missing acknowledgment.
                    response = await asyncio.to_thread(_recv, sock)
                    states = {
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
                        "PURPOSE_GRANT_NOT_CURRENT",
                        "WORKER_RELEASE_MISMATCH",
                        "CARRIER_GENERATION_MISMATCH",
                        "MANAGER_INVOCATION_MISMATCH",
                        "OBSERVER_AUTHORITY_UNAVAILABLE",
                    }
                    if (
                        isinstance(response, dict)
                        and isinstance(response.get("standing"), str)
                        and response["standing"] in states
                        and response == result(response["standing"])
                        and response.get("externalFinancialWriteAttempted") is False
                    ):
                        return response
                    return result(PENDING)
                except FileNotFoundError, ProcessLookupError, BrokenPipeError, ConnectionResetError:
                    return result("ISSUER_PEER_GONE")
                finally:
                    os.close(fd)
        finally:
            try:
                final = path.lstat()
                if (final.st_dev, final.st_ino) == (initial.st_dev, initial.st_ino):
                    path.unlink()
            except FileNotFoundError:
                pass
