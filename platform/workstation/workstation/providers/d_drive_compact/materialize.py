#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import sys
from pathlib import Path

HERE=Path(__file__).resolve().parent
FILES={
  HERE/'d_drive_compact_gate_r3.py': Path('/mnt/d/OrdivonStudio/d-drive-compact-gate-r3.py'),
  HERE/'DDriveOfflineCompactR3.ps1': Path('/mnt/d/OrdivonStudio/d-drive-offline-compact-r3.ps1'),
  HERE/'DDriveCompactAuthorizeR4.ps1': Path('/mnt/d/OrdivonStudio/d-drive-compact-authorize-r4.ps1'),
  HERE/'DDriveCompactRunR3.ps1': Path('/mnt/d/OrdivonStudio/d-drive-compact-run-r3.ps1'),
}
RECEIPT=Path('/mnt/c/ProgramData/Ordivon/Workstation/Providers/receipts/d-drive-compact-r3.json')

def digest(path:Path)->str:
    return 'sha256:'+hashlib.sha256(path.read_bytes()).hexdigest()

def atomic_json(path:Path,payload:dict)->None:
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_name(path.name+'.tmp');tmp.write_text(json.dumps(payload,indent=2,sort_keys=True)+'\n',encoding='utf-8');tmp.replace(path)

def materialize()->dict:
    rows=[]
    for src,dst in FILES.items():
        dst.parent.mkdir(parents=True,exist_ok=True)
        data=src.read_bytes(); tmp=dst.with_name(dst.name+'.tmp'); tmp.write_bytes(data); tmp.replace(dst)
        if dst.suffix=='.py': dst.chmod(0o755)
        rows.append({'source':str(src),'sourceSha256':digest(src),'target':str(dst),'targetSha256':digest(dst)})
    payload={'schemaVersion':1,'kind':'ordivon.workstation.d-drive-compact-r3-materialization','files':rows}
    atomic_json(RECEIPT,payload);return payload

def _observe_regular(path: Path) -> dict:
    """Read-only, bounded, exact-file observation; aliases are not duplicates.

    The observations describe one open file, not an atomic deletion fence.
    No evidence of the file's runtime consumers is implied by equal bytes.
    """
    try:
        before = path.lstat()
    except FileNotFoundError:
        return {"standing": "ABSENT", "present": False}
    except OSError:
        return {"standing": "UNKNOWN", "present": None}
    if not stat.S_ISREG(before.st_mode) or before.st_size > 8 * 1024 * 1024:
        return {"standing": "UNKNOWN", "present": True}
    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)
    try:
        # An aliased ancestor may point outside the declared carrier. This
        # comparison is observational, not an atomic path-resolution fence.
        if path.resolve(strict=True) != path.absolute():
            return {"standing": "UNKNOWN", "present": True}
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or identity(opened) != identity(before):
                return {"standing": "UNKNOWN", "present": True}
            payload = stream.read(8 * 1024 * 1024 + 1)
            after = os.fstat(stream.fileno())
        if (len(payload) != before.st_size or identity(after) != identity(before)
                or identity(path.lstat()) != identity(before)):
            return {"standing": "UNKNOWN", "present": True}
    except OSError:
        return {"standing": "UNKNOWN", "present": True}
    return {
        "standing": "OBSERVED", "present": True, "sha256": "sha256:" + hashlib.sha256(payload).hexdigest(),
        "logicalBytes": before.st_size, "allocatedBytes": before.st_blocks * 512,
        "fileIdentity": (before.st_dev, before.st_ino), "linkCount": before.st_nlink,
    }


def status() -> dict:
    """Expose redundant representations and unresolved retention roots.

    I: existing source/target mapping, O: per-path observation and standing.
    Equal current bytes identify a review candidate, never consumer release.
    Missing/ambiguous evidence keeps the object; no physical effect occurs.
    Source, target and runtime consumer observations remain independent.
    """
    rows = []
    for src, dst in FILES.items():
        source = _observe_regular(src)
        target = _observe_regular(dst)
        same = (source["standing"] == target["standing"] == "OBSERVED"
                and source["sha256"] == target["sha256"])
        if target["standing"] == "ABSENT":
            standing = "ABSENT"
        elif same:
            standing = "EXACT_COPY_REVIEW"
        elif source["standing"] == target["standing"] == "OBSERVED":
            standing = "DIVERGENT_RETAIN"
        else:
            standing = "UNKNOWN_RETAIN"
        if same:
            relation = ("SAME_INODE" if source["fileIdentity"] == target["fileIdentity"]
                        else "DISTINCT_INODES")
        else:
            relation = "NOT_QUALIFIED"
        rows.append({
            "source": str(src), "sourceSha256": source.get("sha256"),
            "target": str(dst), "present": target["present"],
            "matches": same, "targetSha256": target.get("sha256"),
            "logicalBytes": target.get("logicalBytes"),
            "allocatedBytes": target.get("allocatedBytes"),
            "linkCount": target.get("linkCount"), "physicalRelation": relation,
            "sourceObservation": source["standing"],
            "targetObservation": target["standing"], "retentionStanding": standing,
        })
    return {
        "schemaVersion": 1, "kind": "ordivon.workstation.d-drive-compact-r3-materialization-status",
        "files": rows, "consumerCoverage": "UNKNOWN", "deleteAuthority": False,
        "allocatedBytesMeaning": "per-path observation, not exclusive reclaimable bytes",
    }


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _pressure(pressure: dict, invalid: list[str]) -> dict:
    """Read the current decision, never a previous sample in the state file."""
    if (pressure.get("kind") != "ordivon.runtime-storage-pressure-observation"
            or type(pressure.get("schemaVersion")) is not int or pressure["schemaVersion"] != 1):
        invalid.append("pressure.schema")
        return {}
    signal = _object(_object(pressure.get("decision")).get("registrySignal"))
    state = _object(pressure.get("state"))
    at = pressure.get("observedAtMs")
    if type(state.get("schemaVersion")) is not int or state["schemaVersion"] != 1:
        invalid.append("pressure.state.schema")
    if (not _count(at) or not _count(state.get("lastObservedAtMs"))
            or state["lastObservedAtMs"] != at
            or json.dumps(signal, sort_keys=True) != json.dumps(state.get("registrySignal"), sort_keys=True)):
        invalid.append("pressure.signalMismatch")
    carrier = _object(signal.get("storageCarrier"))
    epoch = signal.get("writerEpoch")
    if (signal.get("backend") != "postgresql" or not isinstance(epoch, str)
            or not re.fullmatch("[0-9a-f]{64}", epoch)
            or not _count(carrier.get("device")) or not _count(carrier.get("inode"))
            or not isinstance(carrier.get("path"), str) or not carrier["path"].startswith("/")):
        invalid.append("pressure.writerOrCarrier")
        return {}
    result = {"writerEpoch": epoch, "observedAtMs": at if _count(at) else None,
              "storageCarrierSha256": hashlib.sha256(json.dumps(carrier, sort_keys=True).encode()).hexdigest()}
    for name in ("jobsTotal", "activeReservations", "heldReservations", "unfinishedTransitionAttempts"):
        if _count(signal.get(name)):
            result[name] = signal[name]
        else:
            invalid.append(f"pressure.{name}")
    # Older installed observers lack these two global roots. Preserve their
    # positive blockers, but never infer zero from absence or a partial pair.
    roots = ("unresolvedJobs", "heldWorkspaceClaims")
    if any(name in signal for name in roots):
        for name in roots:
            if _count(signal.get(name)):
                result[name] = signal[name]
            else:
                invalid.append(f"pressure.{name}")
        if not invalid and result["unresolvedJobs"] > result["jobsTotal"]:
            invalid.append("pressure.unresolvedJobsExceedsTotal")
    if "protectedJobs" in signal:
        protected = signal["protectedJobs"]
        if (not _count(protected) or not all(name in result for name in roots)
                or not result["unresolvedJobs"] <= protected <= result.get("jobsTotal", -1)):
            invalid.append("pressure.protectedJobs")
        else:
            result["protectedJobs"] = protected
    return {} if invalid else result


def pg_blockers(observations: dict) -> dict:
    """Two independent receipts can identify blockers but cannot certify their absence."""
    pressure_errors = []
    page_errors = []
    gaps = ["sameRuntimeSchemaEpochPrincipal", "globalSettlementCensus",
            "admissionClosure", "externalEffects", "offlineRootsAndBackup"]
    pressure = _pressure(_object(observations.get("pressure")), pressure_errors)
    if not {"unresolvedJobs", "heldWorkspaceClaims"} <= pressure.keys():
        gaps.append("globalPendingJobsAndClaims")
    if "protectedJobs" not in pressure:
        gaps.append("globalWorkspaceProtectionRoots")
    blockers = {k: pressure[k] for k in ("activeReservations", "heldReservations",
                                        "unfinishedTransitionAttempts", "unresolvedJobs",
                                        "heldWorkspaceClaims", "protectedJobs") if pressure.get(k)}
    # Runtime job.list returns a principal-scoped PgSettlement projection, NOT
    # a global census. Its current wire schema exports neither epoch nor principal.
    page = _object(observations.get("jobList"))
    rows = page.get("jobs")
    if set(page) != {"jobs", "nextCursor"} or not isinstance(rows, list) or len(rows) > 100:
        page_errors.append("job.list.schema")
        rows = []
    jobs = {}
    seen = set()
    for i, row in enumerate(rows):
        row = _object(row)
        job = row.get("jobId")
        terminal, recovery = row.get("executionTerminal"), row.get("recoveryRequired")
        delivery = row.get("deliveryDisposition")
        if (not isinstance(job, str) or not job or job in seen
                or type(terminal) is not bool or type(recovery) is not bool
                or delivery not in ("unknown", "reconciliation_required", "in_progress", "committed")):
            page_errors.append(f"job.list.rows[{i}]")
            continue
        seen.add(job)
        reasons = []
        if not terminal:
            reasons.append("nonterminal")
        if recovery:
            reasons.append("recoveryRequired")
        if delivery in ("unknown", "reconciliation_required"):
            reasons.append(delivery)
        if (delivery == "in_progress" and terminal) or (delivery == "committed" and not terminal):
            page_errors.append(f"job.list.rows[{i}]")
        if reasons:
            jobs[f"jobList.jobs[{i}]"] = reasons
    cursor = page.get("nextCursor")
    if cursor is not None:
        last = _object(rows[-1]) if rows else {}
        if (not _count(last.get("createdAtMs")) or not isinstance(last.get("jobId"), str)
                or not _count(_object(cursor).get("createdAtMs"))
                or cursor != {k: last[k] for k in ("createdAtMs", "jobId")}):
            page_errors.append("job.list.nextCursor")
    if page_errors:
        jobs, cursor = {}, None
    elif cursor is not None:
        gaps.append("job.list.morePages")
    return {
        "schemaVersion": 1, "kind": "ordivon.workstation.pg-maintenance-observation",
        "standing": "BLOCKED" if blockers or jobs else "INCOMPLETE", "compactAuthorized": False,
        "pressure": pressure, "blockers": blockers, "jobBlockers": jobs,
        "scope": "principal_page_only",
        "nextCursorRef": "jobList.nextCursor" if cursor is not None else None,
        "sharedCut": dict.fromkeys(("runtimeId", "pgSchema", "writerEpoch", "principal")),
        "gaps": gaps, "invalidEvidence": pressure_errors + page_errors,
        "sources": {"pressure": "ordivon-runtime-pressure-control observe-pg --qualified-state",
                    "jobList": "job.list"},
    }


def _unique(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def _finite(token: str) -> float:
    number = float(token)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("materialize", "status", "pg-blockers"),
                        help="pg-blockers reads {pressure: observe-pg response, jobList: job.list response} from stdin")
    args = parser.parse_args()
    if args.command == "pg-blockers":
        try:
            raw = sys.stdin.buffer.read(2**21 + 1)
            if len(raw) > 2**21:
                raise ValueError("oversize input")
            value = json.loads(raw, object_pairs_hook=_unique,
                               parse_float=_finite, parse_constant=_finite)
            report = pg_blockers(_object(value))
            report["inputSha256"] = hashlib.sha256(raw).hexdigest()
        except (ValueError, RecursionError):
            report = pg_blockers({})
            report["invalidEvidence"].append("invalidJson")
        print(json.dumps(report, sort_keys=True))
        return 2 if report["invalidEvidence"] else 0
    print(json.dumps(materialize() if args.command == "materialize" else status(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
