#!/usr/bin/env python3
"""Read-only Gateway release and retained resident observer.

After the immutable release pointer is switched, systemd
Type=simple can report Started *before* the application or new PID are ready.
This observer neither installs nor restarts; caller owns production rollback.
External authenticated ChatGPT/Cloudflare business calls remain separate.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

PREFIX = Path("/opt/ordivon/gateway")
PROC_ROOT = Path("/proc")
CALLBACK_SOURCE = Path("/run/private/ordivon-network-v2-gateway-callback")
UNIT = "ordivon-gateway.service"
SHA40 = re.compile(r"^[0-9a-f]{40}$")


def _systemctl_value(property_name: str) -> str:
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", UNIT, "-p", property_name, "--value"],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
    )
    return result.stdout.strip()


def _local_health() -> bool:
    """Only HTTP200 from exact local /health qualifies a process as ready."""
    connection = http.client.HTTPConnection("127.0.0.1", 8899, timeout=2)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        response.read(256)
        return response.status == 200
    finally:
        connection.close()


def _local_anonymous_denied() -> bool:
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": "gateway-readiness-anonymous",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "gateway-readiness", "version": "1"},
            },
        },
        separators=(",", ":"),
    ).encode()
    connection = http.client.HTTPConnection("127.0.0.1", 8899, timeout=4)
    try:
        connection.request(
            "POST",
            "/mcp",
            payload,
            {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
            },
        )
        return connection.getresponse().status in (401, 403)
    finally:
        connection.close()


def _source_and_process(
    expected_release: Path, prior_pid: int | None
) -> tuple[bool, int | None, str]:
    """Read the physical process, never infer it from symlink/systemctl alone."""
    current = PREFIX / "current"
    if current.resolve() != expected_release:
        return False, None, "EXPECTED_SOURCECUT_NOT_CURRENT"
    if (
        not expected_release.is_dir()
        or expected_release.is_symlink()
        or not expected_release.resolve().is_relative_to(PREFIX / "releases")
    ):
        return False, None, "IMMUTABLE_RELEASE_UNOBSERVABLE"
    if _systemctl_value("ActiveState") != "active":
        return False, None, "SYSTEMD_NOT_ACTIVE"
    if _systemctl_value("SubState") != "running":
        return False, None, "SYSTEMD_NOT_RUNNING"
    if _systemctl_value("User") != "ordivon-gateway":
        return False, None, "GATEWAY_SERVICE_IDENTITY_DRIFT"
    pid_text = _systemctl_value("MainPID")
    if not pid_text.isdecimal() or int(pid_text) < 1:
        return False, None, "SYSTEMD_PID_NOT_OBSERVED"
    pid = int(pid_text)
    if prior_pid is not None and pid == prior_pid:
        return False, pid, "PREVIOUS_PROCESS_STILL_OWNING_SERVICE"
    process_dir = PROC_ROOT / str(pid) / "cwd"
    if not process_dir.exists():
        return False, pid, "NATIVE_PROCESS_NOT_PRESENT"
    if process_dir.resolve() != expected_release:
        return False, pid, "PROCESS_STILL_RUNNING_OTHER_SOURCECUT"
    return True, pid, "CURRENT_PROCESS_MATCHES_EXPECTED_RELEASE"


def observe(expected_sha: str, prior_pid: int | None, *, timeout_seconds: float) -> dict[str, Any]:
    if not SHA40.fullmatch(expected_sha) or timeout_seconds < 0 or timeout_seconds > 60:
        raise ValueError("expected a 40-character release SHA and bounded timeout")
    expected = PREFIX / "releases" / expected_sha
    deadline = time.monotonic() + timeout_seconds
    attempt = 0
    last_reason = "NOT_YET_OBSERVED"
    last_pid: int | None = None
    health_observed = False
    deny_observed = False

    while True:
        attempt += 1
        try:
            current, pid, reason = _source_and_process(expected, prior_pid)
            last_pid, last_reason = pid, reason
            if current:
                health_observed = _local_health()
                if health_observed:
                    deny_observed = _local_anonymous_denied()
                    if deny_observed:
                        # Revalidate after HTTP calls, not only before them.
                        still_current, final_pid, reason = _source_and_process(expected, prior_pid)
                        if still_current and final_pid == pid:
                            return {
                                "schemaVersion": 1,
                                "kind": "ordivon.gateway-running-release-readiness",
                                "status": "READY",
                                "expectedSourceCut": expected_sha,
                                "observedMainPid": pid,
                                "attempts": attempt,
                                "localHealthHttp200": True,
                                "localAnonymousMcpDenied": True,
                                "authenticatedExternalAgentConsumer": "UNVERIFIED",
                                "truthBoundary": (
                                    "Exact running systemd PID+cwd/installed SourceCut and local "
                                    "HTTP health/anonymous deny only. Connected authenticated "
                                    "ChatGPT Agent and Host domain acceptance require separate "
                                    "real client evidence. No restart, promotion, rollback, "
                                    "credential read or Security decision is performed."
                                ),
                            }
                        last_reason = reason if not still_current else "PID_CHANGED_DURING_CANARY"
                    else:
                        last_reason = "LOCAL_ANONYMOUS_DENIAL_NOT_PROVEN"
                else:
                    last_reason = "LOCAL_HTTP_HEALTH_NOT_READY"
        except OSError, subprocess.SubprocessError, ValueError, TimeoutError:
            last_reason = "PHYSICAL_READINESS_UNOBSERVABLE"
        if time.monotonic() >= deadline:
            break
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    return {
        "schemaVersion": 1,
        "kind": "ordivon.gateway-running-release-readiness",
        "status": "NO_GO",
        "reason": last_reason,
        "expectedSourceCut": expected_sha,
        "observedMainPid": last_pid,
        "attempts": attempt,
        "localHealthHttp200": health_observed,
        "localAnonymousMcpDenied": deny_observed,
        "authenticatedExternalAgentConsumer": "UNVERIFIED",
        "truthBoundary": "Read-only readiness observer; not an authorization or rollback decision.",
    }


def _expected_resident_uid() -> int:
    import pwd

    return pwd.getpwnam("ordivon-gateway").pw_uid


def _observed_resident_uid(pid: int) -> int | None:
    with (PROC_ROOT / str(pid) / "status").open("rb") as process:
        raw = process.read(8193)
    if len(raw) > 8192:
        return None
    matches = re.findall(rb"(?m)^Uid:[ \t]+[0-9]+[ \t]+([0-9]+)[ \t]+[0-9]+[ \t]+[0-9]+$", raw)
    return int(matches[0]) if len(matches) == 1 else None


def _shared_events_configured(pid: int) -> bool:
    prefix = b"ORDIVON_GATEWAY_EVENTS_"
    on, pilot = (prefix + suffix for suffix in (b"ON_INGRESS", b"PILOT"))
    flags: dict[bytes, bytes] = {}
    # The kernel exposes one framed environment. Retain only these two flags.
    with (PROC_ROOT / str(pid) / "environ").open("rb") as proc:
        raw = proc.read(262145)
    if len(raw) > 262144:
        return False
    for entry in raw.split(b"\0"):
        name, _, value = entry.partition(b"=")
        if name in (on, pilot):
            if name in flags:
                return False
            flags[name] = value.strip().lower()
    return flags.get(on) in (b"1", b"true", b"yes") and flags.get(pilot) in (
        None,
        b"0",
        b"false",
        b"no",
    )


_CALLBACK_VIEW_MEMBERS = frozenset(("connect.sock", "resolve.sock", "generation.json"))


def _require_callback_view_members(directory: Path) -> None:
    if frozenset(os.listdir(directory)) != _CALLBACK_VIEW_MEMBERS:
        raise ValueError("Callback mount unavailable")


def _callback_mount_digest(pid: int) -> str:
    mounted = PROC_ROOT / str(pid) / "root" / "run/ordivon-gateway-callback"
    custody = CALLBACK_SOURCE.stat(follow_symlinks=False)
    source_view = CALLBACK_SOURCE / "view"
    view = source_view.stat(follow_symlinks=False)
    live_view = mounted.stat(follow_symlinks=False)
    if (
        not stat.S_ISDIR(custody.st_mode)
        or (custody.st_uid, stat.S_IMODE(custody.st_mode)) != (0, 0o700)
        or not stat.S_ISDIR(view.st_mode)
        or (view.st_uid, stat.S_IMODE(view.st_mode)) != (0, 0o711)
        or not stat.S_ISDIR(live_view.st_mode)
        or (view.st_dev, view.st_ino) != (live_view.st_dev, live_view.st_ino)
        or not os.statvfs(mounted).f_flag & os.ST_RDONLY
    ):
        raise ValueError("Callback mount unavailable")
    _require_callback_view_members(source_view)
    _require_callback_view_members(mounted)
    observed: os.stat_result | None = None
    for name in ("connect.sock", "resolve.sock", "generation.json"):
        path = mounted / name
        original = source_view / name
        src = original.stat(follow_symlinks=False)
        actual = path.stat(follow_symlinks=False)
        stamp = name == "generation.json"
        kind = stat.S_ISREG if stamp else stat.S_ISSOCK
        if (
            (src.st_dev, src.st_ino) != (actual.st_dev, actual.st_ino)
            or src.st_uid != 0
            or not kind(src.st_mode)
            or not os.statvfs(path).f_flag & os.ST_RDONLY
        ):
            raise ValueError("Callback mount unavailable")
        if stamp:
            observed = actual

    fd = os.open(mounted / "generation.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as frame:
        held = os.fstat(frame.fileno())
        if (
            observed is None
            or (observed.st_dev, observed.st_ino) != (held.st_dev, held.st_ino)
            or not stat.S_ISREG(held.st_mode)
            or (held.st_uid, stat.S_IMODE(held.st_mode)) != (0, 0o444)
            or not os.fstatvfs(frame.fileno()).f_flag & os.ST_RDONLY
        ):
            raise ValueError("Callback descriptor unavailable")
        body = frame.read(4097)
    if not body or len(body) > 4096:
        raise ValueError("Callback descriptor unbounded")
    _require_callback_view_members(source_view)
    _require_callback_view_members(mounted)
    return hashlib.sha256(body).hexdigest()


def _native_callback_authorized() -> bool:
    result = subprocess.run(
        [
            "/usr/bin/python",
            "-IB",
            "/usr/local/libexec/network-v2/gateway-callback-dns-capability.py",
            "authorize-transport",
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=8,
    )
    return result.returncode == 0


def check_retained_resident(
    source: str, pid: str, invocation: str, generation: str, scope_sha: str
) -> dict[str, Any]:
    """Observe preserved serving/process identity; never certify a scoped effect."""
    result: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": "ordivon.gateway-retained-resident-observation",
        "status": "NO_GO",
        "reason": "INVALID_RETAINED_QUALIFICATION",
        "scopeClosure": "UNVERIFIED",
        "eventsWorkerHealth": "UNVERIFIED",
        "pgScopeState": "UNVERIFIED",
        "truthBoundary": (
            "Bounded observation, not an atomic or continuing service guarantee. "
            "The caller supplies a scope receipt digest for correlation only. "
            "This observer does not verify receipt origin, scoped unsubscribe, authorization "
            "withdrawal, PG isolation, persistent configuration, Events worker liveness, or delivery."
        ),
    }
    if not (
        SHA40.fullmatch(source)
        and re.fullmatch(r"[1-9][0-9]{0,9}", pid)
        and re.fullmatch(r"[0-9a-f]{32}", invocation)
        and re.fullmatch(r"[0-9a-f]{64}", generation)
        and re.fullmatch(r"[0-9a-f]{64}", scope_sha)
    ):
        return result

    expected = int(pid)
    release = PREFIX / "releases" / source

    def check() -> str | None:
        ready, observed, why = _source_and_process(release, None)
        if not ready:
            return why
        if observed != expected:
            return "RESIDENT_PROCESS_CHANGED"
        if _systemctl_value("InvocationID") != invocation:
            return "RESIDENT_INVOCATION_CHANGED"
        if expected_uid <= 0 or _observed_resident_uid(expected) != expected_uid:
            return "RESIDENT_UID_CHANGED"
        if not _shared_events_configured(expected):
            return "SHARED_EVENTS_NOT_CONFIGURED"
        if _callback_mount_digest(expected) != generation:
            return "CALLBACK_GENERATION_CHANGED"
        return None

    try:
        expected_uid = _expected_resident_uid()
        reason = check()
        if reason is None and not _local_health():
            reason = "LOCAL_HTTP_HEALTH_NOT_READY"
        if reason is None and not _native_callback_authorized():
            reason = "NATIVE_CALLBACK_OWNER_UNAVAILABLE"
        if reason is None:
            reason = check()
        # Close the process bracket after the final descriptor/namespace sample.
        if reason is None and _systemctl_value("MainPID") != pid:
            reason = "RESIDENT_PROCESS_CHANGED"
        if reason is None and _systemctl_value("InvocationID") != invocation:
            reason = "RESIDENT_INVOCATION_CHANGED"
        if reason is None and (PREFIX / "current").resolve() != release:
            reason = "EXPECTED_SOURCECUT_NOT_CURRENT"
    except ImportError, KeyError, OSError, ValueError, subprocess.SubprocessError:
        reason = "RESIDENT_OBSERVATION_UNAVAILABLE"
    result["callerScopeReceiptSha256"] = scope_sha
    if reason is None:
        result.update(
            status="RESIDENT_RETAINED",
            reason="SAME_RESIDENT_PROCESS_AND_CALLBACK_OWNER",
            observedSourceCut=source,
            observedMainPid=expected,
            observedEffectiveUid=expected_uid,
            observedInvocationId=invocation,
            generationDescriptorSha256=generation,
            localHealthHttp200=True,
            nativeCallbackOwnerAuthorized=True,
        )
    else:
        result["reason"] = reason
    return result


def _check_policy_pair(expected: list[str], wire: bytes, now_ms: int) -> str:
    """Correlate supplied records only. No credential, HTTP call, or authority is involved."""

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("ambiguous input")
        return result

    def uuid_text(value):
        return isinstance(value, str) and str(uuid.UUID(value)) == value

    if len(wire) > 65536:
        return "INVALID_CAPTURE"
    policy, positive_input, negative_input, max_age = expected
    if (
        not all(re.fullmatch(r"sha256:[0-9a-f]{64}", x) for x in expected[:3])
        or positive_input == negative_input
        or not (max_age.isascii() and max_age.isdecimal())
    ):
        return "INVALID_EXPECTATIONS"
    rows = json.loads(wire.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(rows, list) or len(rows) != 2:
        return "INVALID_CAPTURE"
    ids, snapshots = set(), set()
    for row, digest, wanted in zip(
        rows, (positive_input, negative_input), (True, False), strict=True
    ):
        if set(row) != {
            "requestId",
            "requestBodyB64",
            "responseStatus",
            "responseRequestId",
            "responseBody",
        }:
            return "INVALID_CAPTURE"
        rid = row["requestId"]
        if not uuid_text(rid) or rid in ids or row["responseRequestId"] != rid:
            return "REQUEST_BINDING_MISMATCH"
        ids.add(rid)
        raw = base64.b64decode(row["requestBodyB64"], validate=True)
        if "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
            return "INPUT_MISMATCH"
        body = row["responseBody"]
        if (
            type(row["responseStatus"]) is not int
            or row["responseStatus"] != 200
            or set(body) != {"decision", "context"}
            or body["decision"] is not wanted
        ):
            return "EXPECTED_DECISION_NOT_OBSERVED"
        if set(body["context"]) != {"ordivonPolicyStanding"}:
            return "STANDING_NOT_OBSERVED"
        s = body["context"]["ordivonPolicyStanding"]
        if (
            type(s["schemaVersion"]) is not int
            or s["schemaVersion"] != 1
            or s["standing"] != "OBSERVED_FOR_DECISION"
        ):
            return "STANDING_NOT_OBSERVED"
        if s["requestId"] != rid or s["inputSha256"] != digest:
            return "REQUEST_BINDING_MISMATCH"
        if s["policySha256"] != policy:
            return "POLICY_MISMATCH"
        t = s["evaluatedAtEpochMs"]
        if type(t) is not int or not 0 <= now_ms - t <= int(max_age) * 1000:
            return "OUTSIDE_EXPECTED_WINDOW"
        i, d = s["instanceId"], s["policyDataCommitment"]
        if not uuid_text(i) or not re.fullmatch(r"hmac-sha256:[0-9a-f]{64}", d):
            return "STANDING_NOT_OBSERVED"
        snapshots.add((i, d))
    return "MATCH" if len(snapshots) == 1 else "SNAPSHOTS_DIFFER"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--expected-sourcecut")
    mode.add_argument(
        "--check-policy-pair",
        nargs=4,
        metavar=(
            "EXPECTED_POLICY_SHA256",
            "ALLOW_INPUT_SHA256",
            "DENY_INPUT_SHA256",
            "MAX_AGE_SECONDS",
        ),
        help="Check two supplied policy observations on stdin, offline; not a live readiness or authorization check.",
    )
    mode.add_argument(
        "--check-retained-resident",
        nargs=5,
        metavar=("SOURCECUT", "PID", "INVOCATION_ID", "GENERATION_SHA256", "SCOPE_RECEIPT_SHA256"),
        help="Verify a known resident stayed running; use an existing scope receipt digest only for correlation.",
    )
    parser.add_argument("--previous-pid", type=int)
    parser.add_argument("--timeout-seconds", type=float)
    args = parser.parse_args()
    if args.check_retained_resident is not None:
        if args.previous_pid is not None or args.timeout_seconds is not None:
            parser.error("--previous-pid and --timeout-seconds require --expected-sourcecut")
        result = check_retained_resident(*args.check_retained_resident)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "RESIDENT_RETAINED" else 3
    if args.check_policy_pair is not None:
        if args.previous_pid is not None or args.timeout_seconds is not None:
            parser.error("--previous-pid and --timeout-seconds require --expected-sourcecut")
        try:
            reason = _check_policy_pair(
                args.check_policy_pair, sys.stdin.buffer.read(65537), time.time_ns() // 1_000_000
            )
        except KeyError, TypeError, ValueError, RecursionError:
            reason = "INVALID_CAPTURE"
        ok = reason == "MATCH"
        print(
            json.dumps(
                {
                    "status": "SUPPLIED_OBSERVATIONS_CONSISTENT" if ok else "NOT_ESTABLISHED",
                    "reason": reason,
                    "truthBoundary": "Offline correlation only; origin, production readiness, current access and effects are not attested.",
                },
                sort_keys=True,
            )
        )
        return 0 if ok else 3
    try:
        result = observe(
            args.expected_sourcecut,
            args.previous_pid,
            timeout_seconds=16.0 if args.timeout_seconds is None else args.timeout_seconds,
        )
    except ValueError:
        result = {
            "schemaVersion": 1,
            "kind": "ordivon.gateway-running-release-readiness",
            "status": "NO_GO",
            "reason": "INVALID_RELEASE_QUALIFICATION",
            "authenticatedExternalAgentConsumer": "UNVERIFIED",
        }
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "READY" else 3


if __name__ == "__main__":
    sys.exit(main())
