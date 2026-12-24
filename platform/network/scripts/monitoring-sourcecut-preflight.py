#!/usr/bin/env python3
"""Fail closed before a Network install could erase existing live monitoring bytes.

Three existing Owner files are compared as exact immutable source-cut values.
The check is deliberately stricter than YAML semantic equivalence: intended
changes require a separately qualified migration, never a silent overwrite.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import urllib.request
from pathlib import Path

from monitoring_graph import prometheus_projection as _prometheus_projection, verify_active_targets

CONFIGS = ("blackbox/blackbox.yml", "prometheus/prometheus.yml", "prometheus/consumer.rules.yml")
SCRAPE_GLOB = "consumers/*.yml"  # Prometheus' native optional-owner fragment contract


def _fragment_paths(root: Path) -> list[Path]:
    """Use only upstream native scrape_config_files, not a custom registry."""
    prometheus = _read_owner_yaml(root / CONFIGS[1])
    patterns = prometheus.get("scrape_config_files") or []
    if not patterns:
        return []
    if patterns != [SCRAPE_GLOB]:
        raise ValueError(f"unsupported Prometheus native fragment set: {patterns}")
    directory = root / "prometheus/consumers"
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("missing or unsafe native Prometheus fragment directory")
    paths = sorted(directory.glob("*.yml"))
    if not paths or any(p.is_symlink() or not p.is_file() for p in paths):
        raise ValueError("missing or unsafe Prometheus consumer fragment")
    return paths


def _all_scrape_jobs(root: Path) -> list[dict]:
    prometheus = _read_owner_yaml(root / CONFIGS[1])
    jobs = prometheus.get("scrape_configs")
    if not isinstance(jobs, list):
        raise ValueError("missing Prometheus scrape_configs")
    result = list(jobs)
    for path in _fragment_paths(root):
        fragment = _read_owner_yaml(path)
        if set(fragment) != {"scrape_configs"} or not isinstance(fragment["scrape_configs"], list):
            raise ValueError(f"invalid native Prometheus fragment structure: {path}")
        result.extend(fragment["scrape_configs"])
    names = [job.get("job_name") for job in result if isinstance(job, dict)]
    if len(names) != len(result) or any(not isinstance(n, str) or not n for n in names) or len(set(names)) != len(names):
        raise ValueError("duplicate Prometheus job name or invalid job name across native fragments")
    return result



def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate monitoring mapping key: {key}")
        result[key] = value
    return result


def _read_owner_yaml(path: Path) -> dict:
    """Reuse upstream yq; do not implement another YAML dialect or parser."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"invalid monitoring source file: {path}")
    result = subprocess.run(
        ["yq", "-o=json", ".", str(path)],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        raise ValueError(f"invalid monitoring YAML: {path}: {result.stderr.strip()}")
    try:
        parsed = json.loads(result.stdout, object_pairs_hook=_no_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid monitoring JSON projection: {path}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"monitoring YAML must be an object: {path}")
    return parsed


def verify_loaded_prometheus(live: Path, loaded: dict) -> int:
    """Read-only consumer-edge seam, not complete process or notification proof."""
    disk = _read_owner_yaml(live / CONFIGS[1])
    expected = _prometheus_projection(disk, (live / "prometheus"))
    observed = _prometheus_projection(loaded, (live / "prometheus"))
    if expected != observed:
        differing = [
            key for key in sorted(expected) if expected[key] != observed[key]
        ]
        raise ValueError(f"loaded Prometheus consumer graph differs: {differing}")
    # Prometheus /status/config intentionally reports the main YAML and fragment
    # references, not the expanded job graph. Never mistake main-only for all.
    return len(_all_scrape_jobs(live))


def verify_loaded_active_targets(live: Path, pool_data: dict, target_data: dict) -> int:
    return verify_active_targets(_all_scrape_jobs(live), pool_data, target_data)


def _api_payload(path: str, port: int = 29090) -> dict:
    # A local observation must not inherit a developer-shell HTTP proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}{path}", timeout=8) as response:
        value = json.load(response, object_pairs_hook=_no_duplicate_keys)
    if value.get("status") != "success":
        raise ValueError(f"Prometheus native API unsuccessful: {path}")
    return value


def verify_loaded_prometheus_local(live: Path) -> int:
    """Only the current locally listening Prometheus API is an observed source."""
    payload = _api_payload("/api/v1/status/config")
    if not isinstance(payload.get("data"), dict):
        raise ValueError("Prometheus loaded config API is not successful")
    source = payload["data"].get("yaml")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Prometheus loaded config API omitted YAML")
    parsed = subprocess.run(
        ["yq", "-o=json", ".", "-"], input=source,
        capture_output=True, text=True, check=False,
    )
    if parsed.returncode != 0:
        raise ValueError("Prometheus loaded config YAML cannot be parsed")
    loaded = json.loads(parsed.stdout, object_pairs_hook=_no_duplicate_keys)
    if not isinstance(loaded, dict):
        raise ValueError("invalid Prometheus loaded config projection")
    count = verify_loaded_prometheus(live, loaded)
    pools = _api_payload("/api/v1/scrape_pools")
    active = _api_payload("/api/v1/targets?state=active")
    if verify_loaded_active_targets(live, pools, active) != count:
        raise ValueError("incomplete loaded Prometheus consumer graph")
    return count


def verify_probe_consumer_edges(source: Path) -> int:
    """Prove configuration graph edges only; not live Blackbox or consumer effects."""
    blackbox = _read_owner_yaml(source / CONFIGS[0])
    modules = blackbox.get("modules")
    jobs = _all_scrape_jobs(source)
    if not isinstance(modules, dict) or not isinstance(jobs, list):
        raise ValueError("missing Blackbox modules or Prometheus scrape_configs")
    names: set[str] = set()
    checked = 0
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError("invalid Prometheus scrape job")
        name = job.get("job_name")
        if not isinstance(name, str) or not name or name in names:
            raise ValueError(f"missing or duplicate Prometheus job name: {name!r}")
        names.add(name)
        if job.get("metrics_path", "/metrics") != "/probe":
            continue
        checked += 1
        params = job.get("params")
        selected = params.get("module") if isinstance(params, dict) else None
        if (not isinstance(selected, list) or len(selected) != 1
                or not isinstance(selected[0], str) or selected[0] not in modules):
            raise ValueError(f"Blackbox probe job {name}: unknown/ambiguous module")
        relabels = job.get("relabel_configs")
        if not isinstance(relabels, list) or not all(isinstance(r, dict) for r in relabels):
            raise ValueError(f"Blackbox probe job {name}: missing relabel configurations")
        if any(r.get("target_label") == "__param_module" for r in relabels):
            raise ValueError(f"Blackbox probe job {name}: dynamically overridden module")
        if not any(
            r.get("target_label") == "__param_target"
            and r.get("source_labels") == ["__address__"]
            for r in relabels
        ):
            raise ValueError(f"Blackbox probe job {name}: target not forwarded to probe")
        if not any(
            r.get("target_label") == "__address__"
            and isinstance(r.get("replacement"), str)
            and bool(r["replacement"])
            for r in relabels
        ):
            raise ValueError(f"Blackbox probe job {name}: exporter endpoint not bound")
    if not checked:
        raise ValueError("no Blackbox probe consumers in monitoring source")
    return checked

def verify(source: Path, live: Path) -> str:
    for label, tree in (("source", source), ("live", live)):
        if tree.is_symlink():
            raise ValueError(f"unmanaged monitoring root: {label}")
    # Source declares the closed set, including Prometheus-native fragments;
    # extra live YAML might still be a consumer, never silently delete it.
    fragments = _fragment_paths(source)
    declared = (*CONFIGS, *(path.relative_to(source).as_posix() for path in fragments))
    for tree in (source, live):
        for folder in ("blackbox", "prometheus"):
            directory = tree / folder
            if directory.is_symlink():
                raise ValueError(f"unmanaged monitoring directory: {folder}")
            if not directory.is_dir():
                continue
            for path in directory.rglob("*"):
                name = path.relative_to(tree).as_posix()
                if path.is_symlink():
                    raise ValueError(f"unmanaged monitoring symlink: {name}")
                if path.is_file() and path.suffix.lower() in {".yml", ".yaml"} and name not in declared:
                    raise ValueError(f"unmanaged monitoring configuration: {name}")
    candidate = []
    for name in declared:
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"invalid source monitoring file: {name}")
        candidate.append(path.read_bytes())
    present = [(live / name).exists() or (live / name).is_symlink() for name in declared]
    if not any(present):
        return "FIRST_INSTALL"
    if not all(present):
        raise ValueError("incomplete live monitoring SourceCut")
    for name, data in zip(declared, candidate, strict=True):
        path = live / name
        if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
            raise ValueError(f"live monitoring differs from source: {name}")
    return "IDENTICAL_SOURCECUT"



HISTORY_CONFIG = "/etc/network-v2/prometheus-history.yml"
LOCAL_CONFIG = "/etc/network-v2/prometheus/prometheus.yml"
HISTORY_DROPIN = "/etc/systemd/system/network-v2-prometheus.service.d/90-history-only.conf"
BRIDGE_JOBS = frozenset(("blackbox-scoped-claude-api", "blackbox-scoped-codex-mcp", "blackbox-vpn-pypi"))


def collector_role(properties: dict[str, str], history_dropin_present: bool) -> str:
    """Use native systemd loaded launch identity, not a separate role registry."""
    if properties.get("NeedDaemonReload") != "no":
        raise ValueError("Prometheus unit reload standing unknown or stale")
    dropins = properties.get("DropInPaths", "").split()
    command = properties.get("ExecStart", "")
    loaded = properties.get("LoadState")
    if loaded == "not-found" and not history_dropin_present and not dropins and not command:
        return "FIRST_INSTALL"
    if loaded != "loaded":
        raise ValueError("Prometheus unit load standing unknown")
    # systemctl displays argv in a native escaped ExecStart property; accept
    # exactly one known config.file operand, not a substring inside another.
    import re
    operands = re.findall(r"(?:^|\s)--config\.file=([^\s;{}]+)", command)
    if operands == [LOCAL_CONFIG] and not history_dropin_present and HISTORY_DROPIN not in dropins:
        return "LOCAL_COLLECTOR"
    if operands == [HISTORY_CONFIG] and history_dropin_present and dropins == [HISTORY_DROPIN]:
        if (properties.get("ActiveState") == "inactive" and properties.get("UnitFileState") == "disabled"
                and properties.get("R0WantsPrometheus") == "no"):
            return "HISTORY_RETIRED"
        return "HISTORY_ONLY"
    raise ValueError("Prometheus launch/profile is inconsistent or foreign")


def native_collector_role() -> str:
    proc = subprocess.run(["systemctl", "show", "network-v2-prometheus.service",
                           "-p", "LoadState", "-p", "NeedDaemonReload",
                           "-p", "DropInPaths", "-p", "ExecStart", "-p", "ActiveState",
                           "-p", "UnitFileState"],
                          capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise ValueError("cannot read native Prometheus unit properties")
    props = _no_duplicate_keys([line.split("=", 1) for line in proc.stdout.splitlines()
                                if "=" in line])
    wants = subprocess.run(["systemctl", "show", "network-v2-r0.target", "-p", "Wants", "--value"],
                           capture_output=True, text=True, check=False)
    if wants.returncode != 0:
        raise ValueError("cannot read native R0 dependencies")
    props["R0WantsPrometheus"] = "yes" if "network-v2-prometheus.service" in wants.stdout.split() else "no"
    path = Path(HISTORY_DROPIN)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("unmanaged history-only dropin")
    return collector_role(props, path.is_file())


def require_native_collector() -> str:
    role = native_collector_role()
    if role in {"HISTORY_ONLY", "HISTORY_RETIRED"}:
        raise ValueError(f"{role}: generic collector installation/verification is inapplicable; use the explicit external-primary sourcecut")
    return role


def verify_history_only_graph(expected, old_pools, old_targets, old_rules,
                              new_pools, new_targets, remote_reads, *, retired: bool = False) -> int:
    for value, key in ((old_pools, "scrapePools"), (old_targets, "activeTargets"),
                       (old_rules, "groups")):
        if value.get("data", {}).get(key) != []:
            raise ValueError("historic source retains active producer or rule")
    names = {job["job_name"] for job in expected}
    if not BRIDGE_JOBS <= names or "windows-native-network" in names:
        raise ValueError("incomplete native WSL source contract")
    observed_pools = new_pools.get("data", {}).get("scrapePools")
    observed_targets = new_targets.get("data", {}).get("activeTargets")
    if not isinstance(observed_pools, list) or not isinstance(observed_targets, list):
        raise ValueError("new primary lacks native graph data")
    if "windows-native-network" in observed_pools:
        raise ValueError("new primary has obsolete federation producer")
    subset = [target for target in observed_targets
              if target.get("scrapePool") in names or target.get("labels", {}).get("job") in names]
    if any(target.get("health") != "up" for target in subset):
        raise ValueError("new primary WSL scrape health unproved")
    count = verify_active_targets(expected,
        {"data": {"scrapePools": [p for p in observed_pools if p in names]}},
        {"data": {"activeTargets": subset}})
    if retired:
        if remote_reads:
            raise ValueError("retired history still referenced by primary")
        return count
    if not isinstance(remote_reads, list) or any(not isinstance(item, dict) or not isinstance(item.get("required_matchers"), dict) for item in remote_reads):
        raise ValueError("invalid exact historical bridge")
    selected = remote_reads
    # Only the process-loaded /status/config projection: v3.17.0
    # Config.String marshals FilterExternalLabels bool with yaml omitempty.
    # Thus missing means loaded false here, not the disk-config default true.
    if (len(selected) != len(BRIDGE_JOBS)
        or {item["required_matchers"].get("job") for item in selected} != BRIDGE_JOBS
        or any(item.get("url") != "http://127.0.0.1:29090/api/v1/read"
               or item.get("read_recent") is not True
               or item.get("filter_external_labels", False) is not False
               or set(item["required_matchers"]) != {"job"} for item in selected)):
        raise ValueError("new primary missing exact historical bridge")
    return count


def _loaded_yaml(port: int) -> dict:
    raw = _api_payload("/api/v1/status/config", port).get("data", {}).get("yaml")
    if not isinstance(raw, str):
        raise ValueError("missing loaded Prometheus YAML")
    result = subprocess.run(["yq", "-o=json", ".", "-"], input=raw, text=True,
                            capture_output=True, check=False)
    if result.returncode:
        raise ValueError("invalid loaded Prometheus YAML")
    data = json.loads(result.stdout, object_pairs_hook=_no_duplicate_keys)
    if not isinstance(data, dict):
        raise ValueError("invalid loaded Prometheus object")
    return data


def verify_history_only_local(source: Path, live: Path, *, retired: bool = False) -> int:
    if native_collector_role() != ("HISTORY_RETIRED" if retired else "HISTORY_ONLY"):
        raise ValueError("history-only role not installed and loaded")
    # Exact source profile and launch bytes are independent of canonical
    # collector files. The native sourcecut never rewrites them.
    for expected, actual in ((source / "prometheus-history.yml", Path(HISTORY_CONFIG)),
                             (source.parent / "systemd/network-v2-prometheus-history-only.conf",
                              Path(HISTORY_DROPIN))):
        if actual.is_symlink() or not actual.is_file() or expected.read_bytes() != actual.read_bytes():
            raise ValueError("history-only source bytes differ")
    if retired:
        expected = [job for job in _all_scrape_jobs(live) if job["job_name"] != "windows-native-network"]
        return verify_history_only_graph(expected, {"data":{"scrapePools":[]}},
            {"data":{"activeTargets":[]}}, {"data":{"groups":[]}},
            _api_payload("/api/v1/scrape_pools", 39090), _api_payload("/api/v1/targets?state=active", 39090),
            _loaded_yaml(39090).get("remote_read", []), retired=True)
    old = _loaded_yaml(29090)
    if any(old.get(name) for name in ("scrape_configs", "scrape_config_files", "rule_files", "remote_write", "remote_read")):
        raise ValueError("historic source contains a producer or another remote store")
    flags = _api_payload("/api/v1/status/flags", 29090).get("data", {})
    if (flags.get("config.file") != HISTORY_CONFIG
        or flags.get("storage.tsdb.path") != "/var/lib/network-v2-prometheus"
        or flags.get("storage.tsdb.retention.time") not in {"7d", "1w"}):
        raise ValueError("historic source storage/launch identity differs")
    expected = [job for job in _all_scrape_jobs(live)
                if job["job_name"] != "windows-native-network"]
    new = _loaded_yaml(39090)
    return verify_history_only_graph(expected,
        _api_payload("/api/v1/scrape_pools", 29090),
        _api_payload("/api/v1/targets?state=active", 29090),
        _api_payload("/api/v1/rules", 29090),
        _api_payload("/api/v1/scrape_pools", 39090),
        _api_payload("/api/v1/targets?state=active", 39090),
        new.get("remote_read", []))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("config"))
    parser.add_argument("--live", type=Path, default=Path("/etc/network-v2"))
    parser.add_argument("--check-loaded-prometheus", action="store_true",
                        help="read-only compare process-loaded Prometheus config to disk")
    parser.add_argument("--check-edges", action="store_true",
                        help="validate exact Prometheus to Blackbox module/target bindings")
    parser.add_argument("--require-native-collector", action="store_true")
    parser.add_argument("--check-history-only", action="store_true")
    parser.add_argument("--check-history-retired", action="store_true")
    args = parser.parse_args()
    try:
        if args.require_native_collector:
            print(f"MONITORING_ROLE={require_native_collector()}")
            return 0
        if args.check_history_only or args.check_history_retired:
            count = verify_history_only_local(args.source, args.live, retired=args.check_history_retired)
            print(f"MONITORING_ROLE={'HISTORY_RETIRED' if args.check_history_retired else 'HISTORY_ONLY'} primaryWslScrapeJobs={count}")
            return 0
        if args.check_loaded_prometheus:
            count = verify_loaded_prometheus_local(args.live)
            print(f"MONITORING_LOADED_CONSUMER_GRAPH=MATCHED scrapeJobs={count}")
            return 0
        if args.check_edges:
            count = verify_probe_consumer_edges(args.source)
            print(f"MONITORING_CONSUMER_EDGES=VALID probeJobs={count}")
            return 0
        standing = verify(args.source, args.live)
    except (ValueError, OSError, urllib.error.URLError) as exc:
        parser.exit(4, f"MONITORING_SOURCECUT=BLOCKED {exc}\n")
    print(f"MONITORING_SOURCECUT={standing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
