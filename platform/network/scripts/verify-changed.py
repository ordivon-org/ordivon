#!/usr/bin/env python3
"""Change-scoped P1/P2 verification using Network's existing native leaves.

No install, service action, provider switch or model invocation. A static pass,
a matched running SourceCut and a scoped HTTPS observation are distinct.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener


NETWORK = Path(__file__).resolve().parents[1]
OWNER = {"P1": "windows-real-chrome", "P2": "codex"}
HAPROXY = "network-v2-windows-vpn-failover.service"
ADAPTER = "network-v2-gluetun-owned-adapter.service"
PROVIDER = "network-v2-gluetun-owned.service"
PROMETHEUS = "network-v2-prometheus.service"
BLACKBOX = "network-v2-blackbox.service"
ADAPTER_SOURCE = "providers/gluetun/config/carrier-adapter.json"
ADAPTER_CONFIG = "/etc/network-v2/browserless/provider-carrier-gluetun-candidate.json"
RECORD = "network:probe_success:unique_fresh"
CODEX_JOB = "blackbox-scoped-codex-mcp"
CODEX_SCRAPE = Path("config/prometheus/consumers/codex.yml")
INSTALLED = Path("/etc/network-v2")
PROM_ENDPOINT = "http://127.0.0.1:29090"


def command(*args: str, timeout: int = 10, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False,
    )


def required(*args: str, cwd: Path | None = None) -> str:
    result = command(*args, cwd=cwd)
    if result.returncode:
        raise ValueError("native command did not produce a usable observation")
    return result.stdout


def revision(ref: str) -> str:
    oid = required("git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", oid):
        raise ValueError("not a Git commit")
    return oid


def selection(base: str, head: str, native_changes: list[str]) -> list[str]:
    selected = {"P1"} if HAPROXY in native_changes else set()
    for path in required("git", "diff", "--name-only", "-z", "--no-renames",
                         "--no-ext-diff", base, head, "--", ":/platform/network").split("\0"):
        if not path:
            continue
        owners = {lane for lane, name in OWNER.items()
                  if path.startswith(f"platform/network/consumers/{name}/")}
        # Shared provider/core/config/tool changes, or unknown Network ownership,
        # must never silently skip either lane.
        selected.update(owners or OWNER)
    return sorted(selected)


@dataclass(frozen=True)
class Generation:
    boot: str
    units: tuple[tuple[str, str], ...]
    started: float


class PendingManagerReload(ValueError):
    """Manager metadata cannot certify the deployed units yet."""


def generation(units: list[str], *, require_loaded: bool = True) -> Generation:
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not re.fullmatch(r"[0-9a-f-]{36}", boot):
        raise ValueError("missing boot identity")
    identities, starts = [], []
    for unit in units:
        output = required(
            "systemctl", "show", "--timestamp=unix", "--no-pager", unit,
            "-pId", "-pLoadState", "-pActiveState", "-pMainPID", "-pInvocationID",
            "-pExecMainStartTimestamp", "-pNeedDaemonReload", cwd=NETWORK,
        )
        fields = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        token = fields.get("InvocationID", "")
        stamp = fields.get("ExecMainStartTimestamp", "")
        reload = fields.get("NeedDaemonReload")
        if require_loaded and reload == "yes":
            raise PendingManagerReload(unit)
        if (
            fields.get("Id") != unit or fields.get("LoadState") != "loaded"
            or fields.get("ActiveState") != "active" or reload not in ("no", "yes")
            or not re.fullmatch(r"[1-9]\d*", fields.get("MainPID", ""))
            or not re.fullmatch(r"[0-9a-f]{32}", token) or int(token, 16) == 0
            or not re.fullmatch(r"@\d+(?:\.\d+)?", stamp)
        ):
            raise ValueError("runtime identity not yet qualified")
        identities.append((token, fields["MainPID"]))
        starts.append(float(stamp[1:]))
    return Generation(boot, tuple(identities), max(starts))


def vector_item(response: dict, labels: dict) -> tuple[float, str]:
    if response["status"] != "success" or response["data"]["resultType"] != "vector":
        raise ValueError("missing native observation")
    (item,) = response["data"]["result"]
    if any(item["metric"].get(k) != v for k, v in labels.items()):
        raise ValueError("wrong consumer identity")
    stamp, value = item["value"]
    if type(stamp) not in (float, int) or not math.isfinite(stamp) or type(value) is not str:
        raise ValueError("invalid native sample")
    return stamp, value


def record_verdict(
    recorded: dict, original: dict, *, expected_job: str, expected_target: str,
    evaluated_at: float, generation_started_at: float, generation_unchanged: bool,
) -> str:
    if not generation_unchanged:
        return "UNKNOWN"
    try:
        record_at, value = vector_item(recorded, {"job": expected_job})
        original_at, scrape_stamp = vector_item(original, {"job": expected_job, "instance": expected_target})
        if (
            not all(math.isfinite(x) for x in (evaluated_at, generation_started_at, float(scrape_stamp)))
            or abs(record_at - evaluated_at) > 0.001 or abs(original_at - evaluated_at) > 0.001
            or not generation_started_at < float(scrape_stamp) <= evaluated_at
            or value not in {"0", "1"}
        ):
            return "UNKNOWN"
    except (AttributeError, KeyError, TypeError, ValueError):
        return "UNKNOWN"
    return "PASS" if value == "1" else "FAIL"


def prometheus(route: str, **query: str) -> dict:
    # Query only the existing local owner. Never use the user's proxy or
    # reproduce the producer's freshness/cardinality/0-or-1 PromQL.
    url = PROM_ENDPOINT + route + "?" + urlencode(query)
    with build_opener(ProxyHandler({})).open(url, timeout=4) as response:
        payload = response.read(262145)
    if len(payload) > 262144:
        raise ValueError("oversized bounded observation")
    return json.loads(payload)


def record_codex(units: list[str]) -> str:
    try:
        units = units + [PROMETHEUS, BLACKBOX]
        before = generation(units)
        cut = command(
            sys.executable, "scripts/native-sourcecut.py",
            "--file", str(CODEX_SCRAPE), str(INSTALLED / "prometheus/consumers/codex.yml"),
            "--file", "config/prometheus/consumer.rules.yml", str(INSTALLED / "prometheus/consumer.rules.yml"),
            "--file", "config/blackbox/blackbox.yml", str(INSTALLED / "blackbox/blackbox.yml"),
            cwd=NETWORK,
        )
        if cut.returncode or cut.stdout.strip() != "MATCH":
            return "UNKNOWN"
        required(sys.executable, "scripts/monitoring-sourcecut-preflight.py",
                 "--live", str(INSTALLED), "--check-loaded-prometheus", cwd=NETWORK)
        scrape = (NETWORK / CODEX_SCRAPE).read_text()
        block = re.split(r"(?m)^\s*-\s+job_name:\s*", scrape)
        (job_block,) = [b for b in block[1:] if b.splitlines()[0].strip() == CODEX_JOB]
        (target,) = re.findall(r"(?m)^\s*-\s+(https://\S+)\s*$", job_block)
        groups = prometheus("/api/v1/rules", type="record")
        if groups["status"] != "success":
            return "UNKNOWN"
        (group,) = [g for g in groups["data"]["groups"]
                    if any(r.get("name") == RECORD and r.get("health") == "ok" for r in g["rules"])]
        observed_at = datetime.fromisoformat(group["lastEvaluation"])
        if observed_at.utcoffset() is None:
            return "UNKNOWN"
        evaluated_at = observed_at.timestamp()
        interval = float(group["interval"])
        if not (math.isfinite(interval) and interval > 0
                and 0 <= time.time() - evaluated_at <= 2 * interval + 2):
            return "UNKNOWN"
        coordinate = {"time": f"{evaluated_at:.3f}"}
        selector = f'{{job="{CODEX_JOB}"}}'
        series = RECORD + selector
        # Evaluate at the SAME native group timestamp: a retained old record
        # cannot fill a missing role for that evaluation.
        recorded = prometheus("/api/v1/query", query=f"{series} and (timestamp({series}) == time())",
                              **coordinate)
        original = prometheus("/api/v1/query", query=f"timestamp(probe_success{selector})",
                              **coordinate)
        return record_verdict(
            recorded, original, expected_job=CODEX_JOB, expected_target=target,
            evaluated_at=evaluated_at, generation_started_at=before.started,
            generation_unchanged=generation(units) == before,
        )
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired):
        return "UNKNOWN"


def haproxy_check() -> str:
    # The HAProxy unit is operator-managed, NOT a fictional Git source file.
    try:
        # The -c disposition is for the manager's declared file, not
        # evidence that a running process has reloaded it.
        before = generation([HAPROXY], require_loaded=False)
        meta = required("systemctl", "show", "--no-pager", HAPROXY,
                        "-pExecStart", "-pRootDirectory", "-pRootImage", "-pWorkingDirectory",
                        "-pBindPaths", "-pBindReadOnlyPaths", cwd=NETWORK)
        fields = dict(line.split("=", 1) for line in meta.splitlines() if "=" in line)
        if fields.get("RootDirectory", "") not in ("", "/") or any(fields.get(k) for k in
                                                               ("RootImage", "BindPaths", "BindReadOnlyPaths")):
            return "UNKNOWN"
        (argv,) = re.findall(r"argv\[\]=(.*?)\s*;\s*ignore_errors=", fields["ExecStart"])
        executable, *args = shlex.split(argv)
        (config,) = [args[i + 1] for i, x in enumerate(args) if x == "-f" and i + 1 < len(args)]
        path = Path(config)
        if (Path(executable).resolve() != Path("/usr/bin/haproxy")
                or not path.is_absolute() or "-C" in args or path.stat().st_size > 524288
                or re.search(r"(?m)^\s*(lua-load(?:-per-thread)?|program)\s", path.read_text())):
            return "UNKNOWN"
        def source_identity():
            stat = path.stat()
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

        source = source_identity()
        rc = command(executable, "-c", "-q", "-f", config, timeout=12,
                     cwd=Path(fields.get("WorkingDirectory") or "/")).returncode
        if generation([HAPROXY], require_loaded=False) != before or source_identity() != source:
            return "UNKNOWN"
        return "PASS" if rc == 0 else "UNKNOWN" if rc in (124, 127) else "FAIL"
    except (KeyError, OSError, ValueError, subprocess.TimeoutExpired):
        return "UNKNOWN"


def live(lane: str, *, changed_haproxy: bool) -> dict:
    name = OWNER[lane]
    prefix = f"network-v2-{name}"
    units = [prefix + "-proxy.service", prefix + "-relay.service", ADAPTER, PROVIDER]
    if lane == "P1" and changed_haproxy:
        units.append(HAPROXY)
    result = {"runningSource": "UNKNOWN", "consumer": "UNKNOWN",
              "consumerScope": "linux-relay-https-not-windows-application"}
    if lane == "P2":
        result["codexMcpTelemetry"] = "UNKNOWN"
    try:
        before = generation(units)
        local_file = f"consumers/{name}/config/sing-box.json"
        config = str(INSTALLED / name / "sing-box.json")
        cut = (
            sys.executable, "scripts/native-sourcecut.py", "--file", local_file, config,
            "--file", ADAPTER_SOURCE, ADAPTER_CONFIG,
            "--unit-loaded", prefix + "-relay.service", "--unit-loaded", prefix + "-proxy.service",
            "--unit-loaded", ADAPTER,
            "--unit-process-file", prefix + "-proxy.service", config, "/usr/bin/sing-box", '["run"]',
            "--unit-process-file", ADAPTER, ADAPTER_CONFIG, "/usr/bin/sing-box", '["run"]',
        )
        source = command(*cut, cwd=NETWORK, timeout=25)
        if source.returncode or source.stdout.strip() != "MATCH":
            if source.returncode == 0 and source.stdout.strip() == "DRIFT":
                result["runningSource"] = "UNKNOWN_SOURCE"
            result["withheldReason"] = "sourcecut-not-matched"
            return result
        result["runningSource"] = "MATCH"
        # Both existing verify leaves use file compares and scoped HTTPS HEAD.
        # Their output can carry endpoints; return only disposition and identity.
        verify = command("task", "--silent", f"consumer:{name}:verify", cwd=NETWORK, timeout=115)
        result["nativeVerifyExit"] = verify.returncode
        if generation(units) != before or required(*cut, cwd=NETWORK).strip() != "MATCH":
            result["runningSource"] = "UNKNOWN"
            result["withheldReason"] = "source-or-generation-changed-during-verify"
            return result
        if verify.returncode == 0:
            event = json.loads(verify.stdout.strip().splitlines()[-1])
            if (
                event.get("kind") == f"ordivon.network-v2.{name}-readiness"
                and event.get("standing") == "READY" and event.get("directFallback") is False
                and event.get("providerEffectAttempted") is False
            ):
                result["consumer"] = "PASS"
        if lane == "P2":
            # This is the existing scoped MCP observation, not the GUI or the
            # general P2 HTTPS result. P1 has no equivalent canonical scrape.
            result["codexMcpTelemetry"] = record_codex(units)
    except PendingManagerReload:
        result["withheldReason"] = "native-manager-reports-unit-reload-needed"
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired):
        result["withheldReason"] = "native-observation-unavailable"
    return result


def verification_exit(result: dict, *, live: bool) -> int:
    phases = [result["static"]]
    if "nativeHaproxyConfig" in result:
        phases.append(result["nativeHaproxyConfig"])
    if live:
        phases.append(result["consumer"])
        if "codexMcpTelemetry" in result:
            phases.append(result["codexMcpTelemetry"])
    return 1 if "FAIL" in phases else 0 if all(v == "PASS" for v in phases) else 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--native-change", action="append", choices=(HAPROXY,), default=[])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="Select only, no validation or live observation")
    mode.add_argument("--live", action="store_true", help="Opt in to existing source-bound HTTPS verify leaves")
    args = parser.parse_args()
    try:
        base, head = revision(args.base), revision(args.head)
        selected = selection(base, head, args.native_change)
        if selected and not args.plan:
            candidate = required("git", "rev-parse", "HEAD", cwd=NETWORK).strip()
            if candidate != head or required("git", "status", "--porcelain=v1",
                                            "--untracked-files=normal", "--", ".", cwd=NETWORK).strip():
                raise ValueError("checkout must match the selected candidate")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        # Do not print caller refs, endpoints, stderr, or command output.
        print(json.dumps({"standing": "UNKNOWN", "reason": "change-input-not-qualified"}))
        return 2
    receipt = {"base": base, "head": head, "selected": selected, "lanes": {}}
    if not selected:
        receipt.update(standing="NO_EFFECT", reason="no-network-owner-input-changed")
        print(json.dumps(receipt, separators=(",", ":")))
        return 0
    exits = []
    for lane in selected:
        result = {"static": "NOT_RUN", "runningSource": "UNKNOWN", "consumer": "UNKNOWN"}
        receipt["lanes"][lane] = result
        if args.plan:
            continue
        try:
            check = command("task", "--silent", f"consumer:{OWNER[lane]}:validate", cwd=NETWORK, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            result["static"] = "UNKNOWN"
            exits.append(2)
            continue
        result["static"] = "PASS" if check.returncode == 0 else "FAIL"
        result["nativeValidateExit"] = check.returncode
        changed_haproxy = HAPROXY in args.native_change
        if lane == "P1" and changed_haproxy:
            result["nativeHaproxyConfig"] = haproxy_check()
        if args.live and check.returncode == 0:
            result.update(live(lane, changed_haproxy=changed_haproxy))
        exits.append(verification_exit(result, live=args.live))
    rc = 1 if 1 in exits else 2 if 2 in exits else 0
    receipt["standing"] = (
        "PLAN_ONLY" if args.plan else "FAIL" if rc == 1 else "UNKNOWN" if rc == 2
        else "LIVE_PASS" if args.live else "STATIC_PASS"
    )
    print(json.dumps(receipt, separators=(",", ":")))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
