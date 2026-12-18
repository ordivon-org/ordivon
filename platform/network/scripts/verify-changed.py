#!/usr/bin/env python3
"""Change-scoped P1/P2 verification using Network's existing native leaves.

No install, service action, provider switch or model invocation. A static pass,
a matched running SourceCut and a scoped HTTPS observation are distinct.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import re
import shlex
import stat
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
G1_FILES = ("network-v2-gluetun-owned.container", "network-v2-gluetun-owned.network")
G1_QUADLET = Path("/etc/containers/systemd")
G1_CONTAINER = "network-v2-gluetun-owned-r1"
UNIT_DIR = Path("/etc/systemd/system")
ADAPTER_CONFIG = "/etc/network-v2/browserless/provider-carrier-gluetun-candidate.json"
RECORD = "network:probe_success:unique_fresh"
CODEX_JOB = "blackbox-scoped-codex-mcp"
CODEX_SCRAPE = Path("config/prometheus/consumers/codex.yml")
PROM_CONFIG = Path("config/prometheus/prometheus.yml")
PROM_RULES = Path("config/prometheus/consumer.rules.yml")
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


def changed_paths(base: str, head: str) -> list[str]:
    return [path for path in required("git", "diff", "--name-only", "-z", "--no-renames",
                                     "--no-ext-diff", base, head, "--", ":/platform/network").split("\0") if path]


def require_checkout(head: str) -> None:
    # recheck ordinary edits across distinct native reads. This is NOT a
    # repository lock or isolation against an adversarial concurrent edit.
    if (required("git", "rev-parse", "HEAD", cwd=NETWORK).strip() != head
            or required("git", "--no-optional-locks", "status", "--porcelain=v1",
                        "--untracked-files=normal", "--", ".", cwd=NETWORK).strip()):
        raise ValueError("checkout no longer matches the selected commit")


def selection(paths: list[str], native_changes: list[str]) -> list[str]:
    selected = {"P1"} if HAPROXY in native_changes else set()
    for path in paths:
        owners = {lane for lane, name in OWNER.items()
                  if path.startswith(f"platform/network/consumers/{name}/")}
        # Shared provider/core/config/tool changes, or unknown Network ownership,
        # must never silently skip either lane.
        selected.update(owners or OWNER)
    return sorted(selected)


@dataclass(frozen=True)
class UnitEpoch:
    name: str
    invocation: str
    pid: int
    started: float
    fragment: Path
    source: str
    dropins: str


@dataclass(frozen=True)
class Generation:
    boot: str
    units: tuple[UnitEpoch, ...]

    @property
    def started(self) -> float:
        return max(unit.started for unit in self.units)

    def unit(self, name: str) -> UnitEpoch:
        (unit,) = [unit for unit in self.units if unit.name == name]
        return unit


class PendingManagerReload(ValueError):
    """Manager metadata cannot certify the deployed units yet."""


def generation(units: list[str], *, require_loaded: bool = True) -> Generation:
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not re.fullmatch(r"[0-9a-f-]{36}", boot):
        raise ValueError("missing boot identity")
    identities = []
    for unit in units:
        output = required(
            "systemctl", "show", "--timestamp=unix", "--no-pager", unit,
            "-pId", "-pLoadState", "-pActiveState", "-pMainPID", "-pInvocationID",
            "-pExecMainStartTimestamp", "-pNeedDaemonReload", "-pFragmentPath", "-pSourcePath",
            "-pDropInPaths", cwd=NETWORK,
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
        identities.append(UnitEpoch(unit, token, int(fields["MainPID"]), float(stamp[1:]),
                                    Path(fields.get("FragmentPath", "")), fields.get("SourcePath", ""),
                                    fields.get("DropInPaths", "")))
    return Generation(boot, tuple(identities))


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


def monitor_yaml(source: Path) -> dict:
    # Match monitoring-sourcecut-preflight's existing upstream YAML parser.
    view = json.loads(required("yq", "-o=json", ".", str(source), cwd=NETWORK))
    if not isinstance(view, dict):
        raise ValueError("invalid monitoring YAML projection")
    return view


def recording_authority() -> tuple[str, str, dict, str]:
    (group, rule), = [
        (group, rule) for group in monitor_yaml(PROM_RULES)["groups"] for rule in group["rules"]
        if rule.get("record") == RECORD
    ]
    if group.get("query_offset") is not None or monitor_yaml(PROM_CONFIG)["global"].get("rule_query_offset") is not None:
        raise ValueError("unsupported recording rule offset")
    (job,) = [job for job in monitor_yaml(CODEX_SCRAPE)["scrape_configs"] if job["job_name"] == CODEX_JOB]
    (target,) = [target for row in job["static_configs"] for target in row["targets"]]
    if not re.fullmatch(r"https://\S+", target):
        raise ValueError("missing or wrong recorded consumer target")
    return group["name"], rule["expr"], rule.get("labels", {}), target


def rule_evaluation(group_name: str, labels: dict) -> tuple[str, str, float]:
    groups = prometheus("/api/v1/rules", type="record")
    if groups["status"] != "success":
        raise ValueError("no active recording rule")
    (group, rule), = [
        (group, rule) for group in groups["data"]["groups"] for rule in group["rules"]
        if rule.get("name") == RECORD
    ]
    if (group["name"] != group_name or group["file"] != str(INSTALLED / PROM_RULES.relative_to("config"))
            or rule["type"] != "recording" or rule["health"] != "ok" or rule.get("labels", {}) != labels):
        raise ValueError("loaded rule identity does not match the candidate")
    return rule["query"], group["lastEvaluation"], float(group["interval"])


def canonical_promql(query: str) -> str:
    formatted = prometheus("/api/v1/format_query", query=query)
    if formatted["status"] != "success" or not isinstance(formatted["data"], str) or not formatted["data"]:
        raise ValueError("cannot normalize the loaded recording rule")
    return formatted["data"]


def prometheus_release() -> tuple[float, tuple[tuple[int, ...], ...]]:
    # Same expression alone cannot bind the sample to the current reload. A
    # retained prior release sample is not admissible even under the same PID.
    # runtimeinfo.lastConfigTime truncates this gauge to whole seconds.
    # The native self-metrics endpoint preserves subsecond load order.
    prefix = "prometheus_config_last_reload_"
    payload = prometheus("/api/v1/status/self_metrics",
                         metric_name_pattern=prefix + "(successful|success_timestamp_seconds)")
    if payload["status"] != "success":
        raise ValueError("no native recording-rule load observation")

    def gauge(suffix: str) -> float:
        (family,) = [row for row in payload["data"] if row["name"] == prefix + suffix and row["type"] == "GAUGE"]
        (metric,) = family["metric"]
        value = metric["gauge"]["value"]
        if metric.get("label") or type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("unbound reload gauge")
        return float(value)

    if gauge("successful") != 1:
        raise ValueError("no successful recording-rule load")
    loaded = gauge("success_timestamp_seconds")
    identities = tuple(preceded_start(INSTALLED / path.relative_to("config"), loaded)
                       for path in (PROM_CONFIG, PROM_RULES, CODEX_SCRAPE))
    return loaded, identities


def record_codex(units: list[str], check_candidate: Callable[[], None] | None = None) -> str:
    try:
        units = units + [PROMETHEUS, BLACKBOX]
        before = generation(units)
        cut = command(
            sys.executable, "scripts/native-sourcecut.py",
            "--file", str(CODEX_SCRAPE), str(INSTALLED / "prometheus/consumers/codex.yml"),
            "--file", str(PROM_CONFIG), str(INSTALLED / PROM_CONFIG.relative_to("config")),
            "--file", str(PROM_RULES), str(INSTALLED / PROM_RULES.relative_to("config")),
            "--file", "config/blackbox/blackbox.yml", str(INSTALLED / "blackbox/blackbox.yml"),
            cwd=NETWORK,
        )
        if cut.returncode or cut.stdout.strip() != "MATCH":
            return "UNKNOWN"
        required(sys.executable, "scripts/monitoring-sourcecut-preflight.py",
                 "--live", str(INSTALLED), "--check-loaded-prometheus", cwd=NETWORK)
        group_name, expected_query, labels, target = recording_authority()
        if check_candidate is not None:
            check_candidate()
        release = prometheus_release()
        group = rule_evaluation(group_name, labels)
        if canonical_promql(group[0]) != canonical_promql(expected_query):
            return "UNKNOWN"
        observed_at = datetime.fromisoformat(group[1])
        if observed_at.utcoffset() is None:
            return "UNKNOWN"
        wall, interval = observed_at.timestamp(), group[2]
        if not (math.isfinite(interval) and interval > 0 and 0 <= time.time() - wall <= 2 * interval + 2):
            return "UNKNOWN"
        selector = f'{{job="{CODEX_JOB}"}}'
        series = RECORD + selector
        # The rule API reports wall time; PromQL exposes the true sample
        # timestamp. Disallow a previous slot even if it is still in lookback.
        found = prometheus("/api/v1/query", query=f"timestamp({series})",
                           time=f"{math.floor(wall * 1000) / 1000:.3f}")
        _, native_stamp = vector_item(found, {"job": CODEX_JOB})
        evaluated_at = float(native_stamp)
        if (not math.isfinite(evaluated_at) or not 0 <= wall - evaluated_at < min(1.0, interval / 2)
                or evaluated_at <= release[0]):
            return "UNKNOWN"
        coordinate = {"time": f"{evaluated_at:.3f}"}
        recorded = prometheus("/api/v1/query", query=f"{series} and (timestamp({series}) == time())",
                              **coordinate)
        original = prometheus("/api/v1/query", query=f"timestamp(probe_success{selector})",
                              **coordinate)
        if check_candidate is not None:
            check_candidate()
        return record_verdict(
            recorded, original, expected_job=CODEX_JOB, expected_target=target,
            evaluated_at=evaluated_at, generation_started_at=max(before.started, release[0]),
            generation_unchanged=(rule_evaluation(group_name, labels) == group
                                  and prometheus_release() == release and generation(units) == before),
        )
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired):
        return "UNKNOWN"


def file_epoch(path: Path) -> tuple[int, int, int, int, int]:
    native = path.lstat()
    if not stat.S_ISREG(native.st_mode):
        raise ValueError("unbound native file")
    return native.st_dev, native.st_ino, native.st_size, native.st_mtime_ns, native.st_ctime_ns


def preceded_start(path: Path, started: float) -> tuple[int, ...]:
    identity = file_epoch(path)
    if not 0.001 < started - max(identity[-2:]) / 1e9 or started > time.time() + 1:
        raise ValueError("native file did not precede the current process")
    return identity


def haproxy_start() -> tuple[str, Path, Path]:
    meta = required("systemctl", "show", "--no-pager", HAPROXY,
                    "-pExecStart", "-pRootDirectory", "-pRootImage", "-pWorkingDirectory",
                    "-pBindPaths", "-pBindReadOnlyPaths", cwd=NETWORK)
    fields = dict(line.split("=", 1) for line in meta.splitlines() if "=" in line)
    if fields.get("RootDirectory", "") not in ("", "/") or any(fields.get(k) for k in
                                                            ("RootImage", "BindPaths", "BindReadOnlyPaths")):
        raise ValueError("alternate HAProxy filesystem authority")
    (argv,) = re.findall(r"argv\[\]=(.*?)\s*;\s*ignore_errors=", fields["ExecStart"])
    executable, *args = shlex.split(argv)
    (config,) = [args[i + 1] for i, x in enumerate(args) if x == "-f" and i + 1 < len(args)]
    path = Path(config)
    if (Path(executable).resolve() != Path("/usr/bin/haproxy")
            or not path.is_absolute() or "-C" in args or file_epoch(path)[2] > 524288
            or re.search(r"(?m)^\s*(lua-load(?:-per-thread)?|program)\s", path.read_text())):
        raise ValueError("unqualified HAProxy validation authority")
    return executable, path, Path(fields.get("WorkingDirectory") or "/")


def haproxy_check() -> str:
    # -c qualifies operator-owned disk configuration; never a loaded receipt.
    try:
        before = generation([HAPROXY], require_loaded=False)
        executable, config, cwd = haproxy_start()
        source = file_epoch(config)
        rc = command(executable, "-c", "-q", "-f", str(config), timeout=12, cwd=cwd).returncode
        if generation([HAPROXY], require_loaded=False) != before or file_epoch(config) != source:
            return "UNKNOWN"
        return "PASS" if rc == 0 else "UNKNOWN" if rc in (124, 127) else "FAIL"
    except (KeyError, OSError, ValueError, subprocess.TimeoutExpired):
        return "UNKNOWN"


def provider_epoch(observation: Generation) -> tuple:
    unit = observation.unit(PROVIDER)
    source, network = (G1_QUADLET / name for name in G1_FILES)
    if (unit.source != str(source) or unit.dropins
            or unit.fragment != Path("/run/systemd/generator") / PROVIDER):
        raise ValueError("Quadlet manager source unbound")
    running, pid, native_start, cid = required(
        "/usr/bin/podman", "container", "inspect", "--format",
        "{{.State.Running}}|{{.State.ConmonPid}}|{{.State.StartedAt.UnixNano}}|{{.Id}}",
        G1_CONTAINER, cwd=NETWORK,
    ).strip().split("|")
    if (running != "true" or pid != str(unit.pid) or not native_start.isdecimal()
            or not re.fullmatch(r"[0-9a-f]{64}", cid)):
        raise ValueError("Quadlet does not own this live provider container")
    started = min(unit.started, int(native_start) / 1e9)
    return cid, native_start, tuple(preceded_start(path, started) for path in (source, network, unit.fragment))


def loaded_lane_files(observation: Generation, name: str) -> tuple:
    prefix = f"network-v2-{name}"
    units = [prefix + "-proxy.service", prefix + "-relay.service", ADAPTER]
    if name == OWNER["P1"]:
        units.append(HAPROXY)
    observed = []
    for key in units:
        native = observation.unit(key)
        if native.fragment != UNIT_DIR / key or native.dropins:
            raise ValueError("loaded unit fragment or overlay is not source-bound")
        observed.append(preceded_start(native.fragment, native.started))
    if name == OWNER["P1"]:
        _, config, _ = haproxy_start()
        observed.append((config, preceded_start(config, observation.unit(HAPROXY).started)))
    return tuple(observed)


def live(lane: str, *, changed_network: bool = False,
         check_candidate: Callable[[], None] | None = None) -> dict:
    name = OWNER[lane]
    prefix = f"network-v2-{name}"
    units = [prefix + "-proxy.service", prefix + "-relay.service", ADAPTER, PROVIDER]
    if lane == "P1":
        units.append(HAPROXY)
    result = {"runningSource": "UNKNOWN", "consumer": "UNKNOWN",
              "consumerScope": "linux-relay-https-not-windows-application"}
    if lane == "P2":
        result["codexMcpTelemetry"] = "UNKNOWN"
    try:
        before = generation(units)
        # Quadlet's Network unit uses create --ignore and may keep an older
        # materialized Podman network even after the container was recreated.
        if changed_network:
            result["withheldReason"] = "changed-quadlet-network-materialization-unbound"
            return result
        local_file = f"consumers/{name}/config/sing-box.json"
        config = str(INSTALLED / name / "sing-box.json")
        cut = (
            sys.executable, "scripts/native-sourcecut.py", "--file", local_file, config,
            "--file", ADAPTER_SOURCE, ADAPTER_CONFIG,
            *(part for file in G1_FILES for part in
              ("--file", f"providers/gluetun/quadlet/{file}", str(G1_QUADLET / file))),
            *(part for unit in (prefix + "-relay.service", prefix + "-proxy.service", ADAPTER) for part in
              ("--file", f"{'providers/gluetun' if unit == ADAPTER else 'consumers/' + name}/systemd/{unit}",
               str(UNIT_DIR / unit), "--unit-loaded", unit)),
            "--unit-loaded", PROVIDER,
            "--unit-process-file", prefix + "-proxy.service", config, "/usr/bin/sing-box", '["run"]',
            "--unit-process-file", ADAPTER, ADAPTER_CONFIG, "/usr/bin/sing-box", '["run"]',
        )
        source = command(*cut, cwd=NETWORK, timeout=25)
        if source.returncode or source.stdout.strip() != "MATCH":
            if source.returncode == 0 and source.stdout.strip() == "DRIFT":
                result["runningSource"] = "UNKNOWN_SOURCE"
            result["withheldReason"] = "sourcecut-not-matched"
            return result
        try:
            provider = provider_epoch(before)
            lane_files = loaded_lane_files(before, name)
        except (KeyError, OSError, ValueError, subprocess.TimeoutExpired):
            result["withheldReason"] = "provider-or-lane-runtime-source-unbound"
            return result
        if check_candidate is not None:
            check_candidate()
        result["runningSource"] = "MATCH"
        # Both existing verify leaves use file compares and scoped HTTPS HEAD.
        # Their output can carry endpoints; return only disposition and identity.
        verify = command("task", "--silent", f"consumer:{name}:verify", cwd=NETWORK, timeout=115)
        result["nativeVerifyExit"] = verify.returncode
        if check_candidate is not None:
            check_candidate()
        if (generation(units) != before or provider_epoch(before) != provider
                or loaded_lane_files(before, name) != lane_files
                or required(*cut, cwd=NETWORK).strip() != "MATCH"):
            result["runningSource"] = "UNKNOWN"
            result["withheldReason"] = "source-or-generation-changed-during-verify"
            return result
        if verify.returncode == 0:
            event = json.loads(verify.stdout.strip().splitlines()[-1])
            if (
                type(event.get("schemaVersion")) is int and event["schemaVersion"] == 1
                and event.get("kind") == f"ordivon.network-v2.{name}-readiness"
                and event.get("standing") == "READY" and event.get("directFallback") is False
                and event.get("providerEffectAttempted") is False
            ):
                result["consumer"] = "PASS"
        if lane == "P2":
            # This is the existing scoped MCP observation, not the GUI or the
            # general P2 HTTPS result. P1 has no equivalent canonical scrape.
            result["codexMcpTelemetry"] = record_codex(units, check_candidate)
            if (generation(units) != before or provider_epoch(before) != provider
                    or loaded_lane_files(before, name) != lane_files
                    or required(*cut, cwd=NETWORK).strip() != "MATCH"):
                raise ValueError("lane epoch changed before telemetry joined")
    except PendingManagerReload:
        result.update(runningSource="UNKNOWN", consumer="UNKNOWN",
                      withheldReason="native-manager-reports-unit-reload-needed")
        if lane == "P2":
            result["codexMcpTelemetry"] = "UNKNOWN"
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired):
        result.update(runningSource="UNKNOWN", consumer="UNKNOWN",
                      withheldReason="native-observation-unavailable")
        if lane == "P2":
            result["codexMcpTelemetry"] = "UNKNOWN"
    return result


def verification_exit(result: dict, *, live: bool) -> int:
    phases = [result["static"]]
    if "providerStatic" in result:
        phases.append(result["providerStatic"])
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
        paths = changed_paths(base, head)
        selected = selection(paths, args.native_change)
        if not args.plan:
            require_checkout(head)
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
    changed_haproxy = HAPROXY in args.native_change
    changed_network = f"platform/network/providers/gluetun/quadlet/{G1_FILES[1]}" in paths
    provider_static = None
    if not args.plan and any(path.startswith("platform/network/providers/gluetun/") for path in paths):
        try:
            provider_static = ("PASS" if command("task", "--silent", "provider:gluetun:validate",
                                                  cwd=NETWORK, timeout=30).returncode == 0 else "FAIL")
        except (OSError, subprocess.TimeoutExpired):
            provider_static = "UNKNOWN"

    def check_candidate():
        require_checkout(head)

    for lane in selected:
        result = {"static": "NOT_RUN", "runningSource": "UNKNOWN", "consumer": "UNKNOWN"}
        receipt["lanes"][lane] = result
        if args.plan:
            continue
        if provider_static is not None:
            result["providerStatic"] = provider_static
        try:
            check_candidate()
            check = command("task", "--silent", f"consumer:{OWNER[lane]}:validate", cwd=NETWORK, timeout=30)
            check_candidate()
        except (OSError, ValueError, subprocess.TimeoutExpired):
            result["static"] = "UNKNOWN"
            exits.append(2)
            continue
        result["static"] = "PASS" if check.returncode == 0 else "FAIL"
        result["nativeValidateExit"] = check.returncode
        if lane == "P1" and changed_haproxy:
            result["nativeHaproxyConfig"] = haproxy_check()
        if (args.live and check.returncode == 0 and provider_static in (None, "PASS")
                and result.get("nativeHaproxyConfig", "PASS") == "PASS"):
            result.update(live(lane, changed_network=changed_network, check_candidate=check_candidate))
        exits.append(verification_exit(result, live=args.live))
    if not args.plan:
        try:
            check_candidate()
        except (OSError, ValueError, subprocess.TimeoutExpired):
            receipt.update(standing="UNKNOWN", reason="candidate-changed-during-verification", lanes={})
            print(json.dumps(receipt, separators=(",", ":")))
            return 2
    rc = 1 if 1 in exits else 2 if 2 in exits else 0
    receipt["standing"] = (
        "PLAN_ONLY" if args.plan else "FAIL" if rc == 1 else "UNKNOWN" if rc == 2
        else "LIVE_PASS" if args.live else "STATIC_PASS"
    )
    print(json.dumps(receipt, separators=(",", ":")))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
