"""Consumer contract: prevent an old repo Network source from erasing live monitors."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from monitoring_test_support import _load, _native_target_fixture


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/monitoring-sourcecut-preflight.py"
CONFIGS = ("blackbox/blackbox.yml", "prometheus/prometheus.yml", "prometheus/consumer.rules.yml")


def _files(root: Path, *, blackbox: bytes = b"modules: {}\n", prometheus: bytes = b"scrape_configs: []\n", rules: bytes = b"groups: []\n"):
    for name, data in zip(CONFIGS, (blackbox, prometheus, rules), strict=True):
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)


@pytest.mark.parametrize("root_link", ["source", "live", "dangling-live"])
def test_monitoring_preflight_rejects_root_symlink_before_install(tmp_path, root_link):
    """A symlink at the root escapes the declared monitoring Owner tree."""
    owner = _load()
    source, live = tmp_path / "source", tmp_path / "live"
    if root_link == "source":
        outside = tmp_path / "outside-source"
        _files(outside)
        source.symlink_to(outside, target_is_directory=True)
    else:
        _files(source)
        outside = tmp_path / "outside-live"
        if root_link == "live":
            outside.mkdir()
        live.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="monitoring root"):
        owner.verify(source, live)


def test_first_install_and_idempotent_sourcecut(tmp_path):
    owner = _load()
    source, live = tmp_path / "source", tmp_path / "live"
    _files(source)
    assert owner.verify(source, live) == "FIRST_INSTALL"
    _files(live)
    assert owner.verify(source, live) == "IDENTICAL_SOURCECUT"


@pytest.mark.parametrize("which", ["blackbox", "prometheus", "rules"])
def test_missing_or_partial_live_sourcecut_fails_closed(tmp_path, which):
    owner = _load()
    source, live = tmp_path / "source", tmp_path / "live"
    _files(source)
    path = live / CONFIGS[0 if which == "blackbox" else 1 if which == "prometheus" else 2]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((source / CONFIGS[0 if which == "blackbox" else 1 if which == "prometheus" else 2]).read_bytes())
    with pytest.raises(ValueError, match="incomplete"):
        owner.verify(source, live)


@pytest.mark.parametrize("which", ["blackbox", "prometheus", "rules"])
def test_live_consumer_drift_refuses_overwrite(tmp_path, which):
    owner = _load()
    source, live = tmp_path / "source", tmp_path / "live"
    _files(source)
    _files(live)
    drifted = live / CONFIGS[0 if which == "blackbox" else 1 if which == "prometheus" else 2]
    drifted.write_bytes(drifted.read_bytes() + b"# live extra consumer\n")
    before = drifted.read_bytes()
    with pytest.raises(ValueError, match="differs"):
        owner.verify(source, live)
    assert drifted.read_bytes() == before



@pytest.mark.parametrize("area", ["source", "live"])
@pytest.mark.parametrize("name", [
    "prometheus/unowned.rules.yml",
    "blackbox/scoped-consumer.yaml",
])
def test_unlisted_monitoring_configs_are_not_accepted(tmp_path, area, name):
    owner = _load()
    source, live = tmp_path / "source", tmp_path / "live"
    _files(source)
    _files(live)
    extra = (source if area == "source" else live) / name
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text("groups: []\n")
    with pytest.raises(ValueError, match="unmanaged monitoring"):
        owner.verify(source, live)
    assert extra.read_text() == "groups: []\n"


def test_first_install_does_not_ignore_preexisting_monitoring_rules(tmp_path):
    owner = _load()
    source, live = tmp_path / "source", tmp_path / "live"
    _files(source)
    extra = live / "prometheus/unowned.rules.yml"
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text("groups: []\n")
    with pytest.raises(ValueError, match="unmanaged monitoring"):
        owner.verify(source, live)


def test_core_install_checks_drift_before_any_live_writes():
    taskfile = (ROOT / "Taskfile.yml").read_text()
    core = taskfile.split("  core:install:", 1)[1].split("  core:verify:", 1)[0]
    guard = "scripts/monitoring-sourcecut-preflight.py"
    assert guard in core
    assert core.index(guard) < core.index("install -d")
    assert core.index(guard) < core.index("install -m")



@pytest.mark.parametrize("valid", [True, False])
def test_rules_stage_offline_uses_native_task_and_promtool(tmp_path, valid):
    task = shutil.which("task")
    if task is None or shutil.which("promtool") is None:
        pytest.skip("requires the native Go Task and Promtool used for Network release")

    stage = tmp_path / "network"
    # Keep the actual public Taskfile and its eagerly read includes/lockfiles.
    shutil.copytree(ROOT, stage, ignore=shutil.ignore_patterns(".pytest_cache", ".task", "__pycache__"))
    rules = stage / "config/prometheus/consumer.rules.yml"
    with rules.open("a", encoding="utf-8") as output:
        output.write("\n# planned rules-only change\n" if valid else "\ngroups: invalid-test-shape\n")

    # No live release tools may be called even on validation failure.
    tripwires = tmp_path / "bin"
    tripwires.mkdir()
    attempts = tmp_path / "effects.log"
    for name in ("systemctl", "sysctl", "install", "curl", "dig", "kill", "prometheus"):
        witness = tripwires / name
        witness.write_text('#!/bin/sh\nprintf "%s\\n" "$0" >> "$NETWORK_EFFECTS"\nexit 99\n')
        witness.chmod(0o755)
    env = dict(os.environ, NETWORK_EFFECTS=str(attempts))
    env["PATH"] = f"{tripwires}{os.pathsep}{Path(task).parent}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        [task, "core:rules:stage"], cwd=stage, env=env,
        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
        check=False,
    )
    assert not attempts.exists(), attempts.read_text() if attempts.exists() else ""
    verdict = "NETWORK_RULES=OFFLINE_VALIDATED LIVE_RULES=NOT_EVALUATED"
    if valid:
        assert result.returncode == 0, result.stdout
        assert verdict in result.stdout
    else:
        assert result.returncode != 0, result.stdout
        assert "consumer.rules.yml" in result.stdout and "does not exist" not in result.stdout
        assert verdict not in result.stdout


def test_checked_in_monitoring_probes_have_bound_modules_and_targets():
    owner = _load()
    assert owner.verify_probe_consumer_edges(ROOT / "config") >= 1


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("unknown-module", "unknown/ambiguous module"),
        ("missing-module", "unknown/ambiguous module"),
        ("missing-target", "target not forwarded"),
        ("dynamic-module", "dynamically overridden module"),
        ("missing-exporter", "exporter endpoint not bound"),
        ("duplicate-job", "duplicate Prometheus job name"),
    ],
)
def test_cross_config_monitoring_consumer_counterexamples_fail_closed(
    tmp_path, mutation, message,
):
    """Separate upstream config checks cannot establish this cross-file consumer edge."""
    import json
    import subprocess

    owner = _load()
    source = tmp_path / "config"
    source.joinpath("blackbox").mkdir(parents=True)
    source.joinpath("prometheus").mkdir(parents=True)
    source.joinpath("blackbox/blackbox.yml").write_text(
        "modules:\n  http_test:\n    prober: http\n    timeout: 5s\n"
    )
    job = {
        "job_name": "consumer-probe",
        "metrics_path": "/probe",
        "params": {"module": ["http_test"]},
        "static_configs": [{"targets": ["https://example.com/"]}],
        "relabel_configs": [
            {"source_labels": ["__address__"], "target_label": "__param_target"},
            {"target_label": "__address__", "replacement": "127.0.0.1:29115"},
        ],
    }
    if mutation == "unknown-module":
        job["params"]["module"] = ["foreign_module"]
    elif mutation == "missing-module":
        job["params"] = {}
    elif mutation == "missing-target":
        job["relabel_configs"].pop(0)
    elif mutation == "dynamic-module":
        job["relabel_configs"].append(
            {"target_label": "__param_module", "replacement": "foreign_module"}
        )
    elif mutation == "missing-exporter":
        job["relabel_configs"].pop(1)
    jobs = [job]
    if mutation == "duplicate-job":
        jobs.append(dict(job))
    source.joinpath("prometheus/prometheus.yml").write_text(
        json.dumps({"scrape_configs": jobs})
    )
    if mutation in {"unknown-module", "missing-target"}:
        # On the live native owner, independently demonstrate that promtool
        # accepts this syntax but cannot validate foreign Blackbox edges.
        # Portable GitHub Network CI does not install promtool, and the
        # graph-negative oracle below must run regardless.
        import shutil

        if shutil.which("promtool"):
            prom = subprocess.run(
                ["promtool", "check", "config", str(source / "prometheus/prometheus.yml")],
                capture_output=True, text=True, check=False,
            )
            assert prom.returncode == 0, prom.stderr
    with pytest.raises(ValueError, match=message):
        owner.verify_probe_consumer_edges(source)


def test_core_validation_invokes_cross_config_consumer_gate():
    taskfile = (ROOT / "Taskfile.yml").read_text()
    native = taskfile.split("  core:validate:", 1)[1].split("  all:validate:", 1)[0]
    assert "monitoring-sourcecut-preflight.py --source config --check-edges" in native

@pytest.mark.parametrize(
    "which",
    ["blackbox", "prometheus"],
)
def test_duplicate_yaml_keys_cannot_launder_a_consumer_edge(tmp_path, which):
    """Upstream yq accepts duplicates but the typed graph must never do so."""
    owner = _load()
    src = tmp_path / "config"
    src.joinpath("blackbox").mkdir(parents=True)
    src.joinpath("prometheus").mkdir(parents=True)
    blackbox = (
        "modules:\n"
        "  http_test: {prober: http, timeout: 5s}\n"
        "  http_test: {prober: tcp, timeout: 5s}\n"
        if which == "blackbox"
        else "modules: {http_test: {prober: http, timeout: 5s}}\n"
    )
    prometheus = (
        "scrape_configs:\n"
        "- job_name: consumer-probe\n"
        "  metrics_path: /probe\n"
        "  params: {module: [http_test], module: [http_test]}\n"
        "  relabel_configs: []\n"
        if which == "prometheus"
        else "scrape_configs: []\n"
    )
    (src / "blackbox/blackbox.yml").write_text(blackbox)
    (src / "prometheus/prometheus.yml").write_text(prometheus)
    with pytest.raises(ValueError, match="duplicate monitoring mapping key"):
        owner.verify_probe_consumer_edges(src)

@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ("remove-job", "loaded Prometheus consumer graph differs"),
        ("wrong-module", "loaded Prometheus consumer graph differs"),
        ("wrong-target", "loaded Prometheus consumer graph differs"),
        ("wrong-exporter", "loaded Prometheus consumer graph differs"),
        ("missing-rule", "loaded Prometheus consumer graph differs"),
        ("duplicate-job", "duplicate Prometheus job name"),
        ("timestamp-trust", "loaded Prometheus consumer graph differs"),
        ("label-trust", "loaded Prometheus consumer graph differs"),
        ("metric-relabel", "loaded Prometheus consumer graph differs"),
        ("environment-proxy", "loaded Prometheus consumer graph differs"),
        ("redirect", "loaded Prometheus consumer graph differs"),
    ],
)
def test_loaded_prometheus_binding_rejects_divergence(tmp_path, mutation, expected):
    """A matching file and active process alone do not certify loaded consumer config."""
    import copy

    owner = _load()
    src = tmp_path / "source"
    _files(src, prometheus=(
        b"scrape_configs:\n"
        b"- job_name: blackbox-probe\n"
        b"  metrics_path: /probe\n"
        b"  params: {module: [test]}\n"
        b"  static_configs: [{targets: ['https://example.com/']}]\n"
        b"  relabel_configs:\n"
        b"  - {source_labels: [__address__], target_label: __param_target}\n"
        b"  - {target_label: __address__, replacement: '127.0.0.1:29115'}\n"
        b"rule_files: [consumer.rules.yml]\n"
    ))
    source = owner._read_owner_yaml(src / "prometheus/prometheus.yml")
    if mutation == "remove-job":
        source["scrape_configs"] = []
    elif mutation == "wrong-module":
        source["scrape_configs"][0]["params"]["module"] = ["foreign"]
    elif mutation == "wrong-target":
        source["scrape_configs"][0]["static_configs"][0]["targets"] = ["https://foreign.invalid/"]
    elif mutation == "wrong-exporter":
        source["scrape_configs"][0]["relabel_configs"][-1]["replacement"] = "127.0.0.1:9999"
    elif mutation == "missing-rule":
        source["rule_files"] = []
    elif mutation == "duplicate-job":
        source["scrape_configs"].append(copy.deepcopy(source["scrape_configs"][0]))
    else:
        field, value = {
            "timestamp-trust": ("honor_timestamps", False),
            "label-trust": ("honor_labels", True),
            "metric-relabel": ("metric_relabel_configs", [{"action": "drop", "regex": ".*"}]),
            "environment-proxy": ("proxy_from_environment", True),
            "redirect": ("follow_redirects", False),
        }[mutation]
        source["scrape_configs"][0][field] = value
    with pytest.raises(ValueError, match=expected):
        owner.verify_loaded_prometheus(src, source)


def test_loaded_prometheus_normalizes_upstream_defaults_and_rule_paths(tmp_path):
    import copy

    owner = _load()
    src = tmp_path / "source"
    _files(src, prometheus=(
        b"scrape_configs:\n"
        b"- job_name: blackbox-probe\n"
        b"  metrics_path: /probe\n"
        b"  params: {module: [test]}\n"
        b"  static_configs: [{targets: ['https://example.com/']}]\n"
        b"  relabel_configs:\n"
        b"  - {source_labels: [__address__], target_label: __param_target}\n"
        b"  - {target_label: __address__, replacement: '127.0.0.1:29115'}\n"
        b"rule_files: [consumer.rules.yml]\n"
    ))
    loaded = copy.deepcopy(owner._read_owner_yaml(src / "prometheus/prometheus.yml"))
    loaded["rule_files"] = [str(src / "prometheus/consumer.rules.yml")]
    for rule in loaded["scrape_configs"][0]["relabel_configs"]:
        rule.update({"action": "replace", "separator": ";"})
        rule.setdefault("replacement", "$1")
    assert owner.verify_loaded_prometheus(src, loaded) == 1


def test_live_core_verify_checks_loaded_process_not_only_disk():
    content = (ROOT / "Taskfile.yml").read_text()
    current = content.split("  core:verify:", 1)[1].split("  core:converge:", 1)[0]
    assert "monitoring-sourcecut-preflight.py --live /etc/network-v2 --check-loaded-prometheus" in current


def test_native_prometheus_fragments_preserve_complete_owner_job_graph() -> None:
    """Native fragments, not a custom registry, are the remaining consumer owners."""
    owner = _load()
    jobs = owner._all_scrape_jobs(ROOT / "config")
    by_name = {job["job_name"]: job for job in jobs}
    assert len(jobs) == len(by_name) == 19
    systemd = by_name["network-node-systemd"]
    assert systemd["static_configs"] == [{"targets": ["127.0.0.1:29100"]}]
    assert systemd["scrape_interval"] == "15s"
    assert systemd["scrape_timeout"] == "5s"
    assert systemd.get("params") is None

    direct = by_name["blackbox-http-ipv4"]
    carrier = by_name["blackbox-path-reference-carrier"]
    alternate = by_name["blackbox-http-ipv4-alternate"]
    assert direct["static_configs"] == carrier["static_configs"]
    assert alternate["static_configs"] != direct["static_configs"]
    assert alternate["params"] == direct["params"] == {"module": ["http_2xx_ipv4"]}
    assert carrier["params"] == {"module": ["http_vpn_2xx_ipv4"]}
    paths = owner._fragment_paths(ROOT / "config")
    assert {path.stem for path in paths} == {
        "claude", "codex", "finance", "model-provider", "supply-chain", "systemd-targets"
    }


def test_native_fragment_sourcecut_rejects_missing_or_altered_consumer(tmp_path) -> None:
    import shutil
    owner = _load()
    source, live = tmp_path / "source", tmp_path / "live"
    for dst in (source, live):
        shutil.copytree(ROOT / "config/blackbox", dst / "blackbox")
        shutil.copytree(ROOT / "config/prometheus", dst / "prometheus")
    assert owner.verify(source, live) == "IDENTICAL_SOURCECUT"
    selected = live / "prometheus/consumers/finance.yml"
    selected.write_bytes(selected.read_bytes() + b"\n# divergent live Finance consumer\n")
    with pytest.raises(ValueError, match="differs"):
        owner.verify(source, live)
    selected.unlink()
    with pytest.raises(ValueError, match="incomplete"):
        owner.verify(source, live)


@pytest.mark.parametrize(
    "mutation", ["missing-pool", "missing-target", "wrong-module", "wrong-exporter", "wrong-scheme", "wrong-instance", "wrong-discovered-address", "extra-query", "duplicate-query", "wrong-direct-scheme"]
)
def test_native_prometheus_loaded_target_oracle_detects_counterexamples(
    mutation: str,
) -> None:
    """A native config check cannot certify that a running process loaded it."""
    import copy

    owner, declared, pool_data, target_data = _native_target_fixture()
    assert owner.verify_loaded_active_targets(ROOT / "config", pool_data, target_data) == len(declared)
    pool_data = copy.deepcopy(pool_data)
    target_data = copy.deepcopy(target_data)
    if mutation == "missing-pool":
        pool_data["data"]["scrapePools"].pop()
    elif mutation == "missing-target":
        target_data["data"]["activeTargets"].pop()
    elif mutation == "wrong-module":
        target_data["data"]["activeTargets"][0]["discoveredLabels"]["__param_module"] = "foreign"
    elif mutation == "wrong-exporter":
        target_data["data"]["activeTargets"][0]["scrapeUrl"] = "http://127.0.0.1:9999/probe?module=http_2xx_ipv4&target=https%3A%2F%2Fexample.com%2F"
    else:
        target = target_data["data"]["activeTargets"][0]
        if mutation == "wrong-scheme":
            target["scrapeUrl"] = target["scrapeUrl"].replace("http:", "https:", 1)
        elif mutation == "wrong-instance":
            target["labels"]["instance"] = "foreign"
        elif mutation == "wrong-discovered-address":
            target["discoveredLabels"]["__address__"] = "foreign"
        elif mutation == "extra-query":
            target["scrapeUrl"] += "&debug=true"
        elif mutation == "duplicate-query":
            target["scrapeUrl"] += "&target=foreign"
        elif mutation == "wrong-direct-scheme":
            direct = next(t for t in target_data["data"]["activeTargets"] if "/metrics" in t["scrapeUrl"])
            direct["scrapeUrl"] = direct["scrapeUrl"].replace("http:", "https:", 1)
    with pytest.raises(ValueError, match="loaded|active target"):
        owner.verify_loaded_active_targets(ROOT / "config", pool_data, target_data)


def test_loaded_graph_permutation_and_all_role_identity_properties():
    """Finite metamorphic check across every source-declared role, no network effects."""
    import copy
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    owner, declared, pools, targets = _native_target_fixture()
    actual = targets["data"]["activeTargets"]
    # Relation order and URL parameter order are immaterial.
    for order in (actual, list(reversed(actual)), actual[1:] + actual[:1]):
        reordered = copy.deepcopy(order)
        for t in reordered:
            url = urlsplit(t["scrapeUrl"])
            t["scrapeUrl"] = urlunsplit(url._replace(query=urlencode(
                list(reversed(parse_qsl(url.query, keep_blank_values=True))))))
        assert owner.verify_active_targets(list(reversed(declared)),
            {"data": {"scrapePools": list(reversed(pools["data"]["scrapePools"]))}},
            {"data": {"activeTargets": reordered}}) == len(declared)
    # Every role must be independently observed; no missing identity,
    # duplicated role, mislabeled target or undeclared request parameter.
    for i in range(len(actual)):
        for mutation in ("omit", "duplicate", "instance", "address", "scheme", "extra"):
            changed = copy.deepcopy(actual)
            t = changed[i]
            if mutation == "omit":
                changed.pop(i)
            elif mutation == "duplicate":
                changed.append(copy.deepcopy(t))
            elif mutation == "instance":
                t["labels"]["instance"] = "foreign"
            elif mutation == "address":
                t["discoveredLabels"]["__address__"] = "foreign"
            elif mutation == "scheme":
                t["scrapeUrl"] = t["scrapeUrl"].replace("http:", "https:", 1)
            else:
                t["scrapeUrl"] += ("&" if "?" in t["scrapeUrl"] else "?") + "foreign="
            with pytest.raises(ValueError):
                owner.verify_active_targets(declared, pools, {"data": {"activeTargets": changed}})


@pytest.mark.parametrize("pools, targets", [
    ({"data": None}, {"data": {}}),
    ({"data": {"scrapePools": [[]]}}, {"data": {}}),
    ({"data": {"scrapePools": ["only"]}}, {"data": {"activeTargets": [None]}}),
])
def test_loaded_graph_malformed_api_is_typed_rejection(pools, targets):
    owner = _load()
    with pytest.raises(ValueError):
        owner.verify_active_targets([{"job_name": "only"}], pools, targets)

@pytest.mark.parametrize("source_state", ("MATCH", "DRIFT", "UNKNOWN"))
@pytest.mark.parametrize("external_ok", (False, True))
def test_core_converge_reaches_verification_under_legal_source_state(tmp_path, source_state, external_ok):
    """Run actual Task control flow with recording substitutes for physical effects."""
    task = shutil.which("go-task") or shutil.which("task")
    assert task, "Network CI requires native Go Task"
    content = (ROOT / "Taskfile.yml").read_text()
    def section(name, next_name):
        return content.split(f"  {name}:\n", 1)[1].split(f"\n  {next_name}:", 1)[0]
    converge = section("core:converge", "accept:connectivity")
    sourcecut = section("core:sourcecut", "core:install")
    # Preserve native Task status and actual source admission; replace only effects.
    install = section("core:install", "core:verify").split("      - task: core:validate", 1)[0]
    trace = tmp_path / "trace"
    (tmp_path / "task").symlink_to(task)
    fake = tmp_path / "systemctl"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$REACH_TRACE"\n')
    fake.chmod(0o755)
    (tmp_path / "Taskfile.yml").write_text(
        "version: '3'\ntasks:\n"
        "  core:converge:\n" + converge + "\n"
        "  core:sourcecut:\n" + sourcecut + "\n"
        "  core:install:\n" + install +
        '      - echo install >> "$REACH_TRACE"\n'
        '      - systemctl restart network-v2-r0.target\n'
        '  core:classify:\n    cmds:\n      - |\n'
        '        if [ "$SOURCE_STATE" = UNKNOWN ]; then exit 2; fi\n'
        '        echo "$SOURCE_STATE"\n'
        '  core:validate:\n    cmds:\n      - echo validate >> "$REACH_TRACE"\n'
        '  core:verify:\n    cmds:\n      - echo verify >> "$REACH_TRACE"\n'
        '      - test "$EXTERNAL_OK" = 1\n'
    )
    result = subprocess.run(
        [task, "--silent", "core:converge"], cwd=tmp_path, capture_output=True,
        text=True, timeout=15,
        env={**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
             "REACH_TRACE": str(trace), "SOURCE_STATE": source_state,
             "EXTERNAL_OK": str(int(external_ok))},
    )
    expected = ["validate"]
    if source_state == "DRIFT":
        expected += ["install", "restart network-v2-r0.target"]
    if source_state != "UNKNOWN":
        expected += ["start network-v2-r0.target",
                     "start network-v2-dnsproxy.service network-v2-singbox.service "
                     "network-v2-blackbox.service network-v2-prometheus.service", "verify"]
    assert trace.read_text().splitlines() == expected, result.stderr
    assert (result.returncode == 0) == (source_state != "UNKNOWN" and external_ok), result.stderr


def test_native_history_role_exact_launch_and_stale_guards():
    owner = _load()
    def props(path, dropin=""):
        return {"LoadState": "loaded", "NeedDaemonReload": "no", "DropInPaths": dropin,
                "ExecStart": "{ argv[]=/usr/bin/prometheus --config.file="+path+" ; }"}
    assert owner.collector_role(props(owner.LOCAL_CONFIG), False) == "LOCAL_COLLECTOR"
    assert owner.collector_role(props(owner.HISTORY_CONFIG, owner.HISTORY_DROPIN), True) == "HISTORY_ONLY"
    retired = {**props(owner.HISTORY_CONFIG, owner.HISTORY_DROPIN), "ActiveState":"inactive",
               "UnitFileState":"disabled", "R0WantsPrometheus":"no"}
    assert owner.collector_role(retired, True) == "HISTORY_RETIRED"
    assert owner.collector_role({**retired,"R0WantsPrometheus":"yes"}, True) == "HISTORY_ONLY"
    assert owner.collector_role({"LoadState":"not-found","NeedDaemonReload":"no"},False) == "FIRST_INSTALL"
    for changed, exists in [(props(owner.LOCAL_CONFIG), True),
                            (props(owner.HISTORY_CONFIG, owner.HISTORY_DROPIN), False),
                            ({**props(owner.HISTORY_CONFIG, owner.HISTORY_DROPIN),"NeedDaemonReload":"yes"},True)]:
        with pytest.raises(ValueError):
            owner.collector_role(changed, exists)


def test_history_only_graph_rejects_duplicate_producer_and_incomplete_bridge():
    owner, expected, pools, targets = _native_target_fixture()
    for row in targets["data"]["activeTargets"]:
        row["health"]="up"
    old_pools={"data":{"scrapePools":[]}}
    old_targets={"data":{"activeTargets":[]}}
    old_rules={"data":{"groups":[]}}
    reads=[{"url":"http://127.0.0.1:29090/api/v1/read",
            "required_matchers":{"job":job},"read_recent":True,"filter_external_labels":False} for job in owner.BRIDGE_JOBS]
    args=[expected,old_pools,old_targets,old_rules,pools,targets,reads]
    assert owner.verify_history_only_graph(*args)==len(expected)
    assert owner.verify_history_only_graph(*args[:-1], [], retired=True)==len(expected)
    with pytest.raises(ValueError, match="retired history"):
        owner.verify_history_only_graph(*args, retired=True)
    for index, invalid in [(1,{"data":{"scrapePools":["duplicate"]}}),
                            (3,{"data":{"groups":[{}]}}),(6,reads[:-1]),
                            (6,reads[:-1]+[{"required_matchers":{},"url":"http://127.0.0.1:29090/api/v1/read"}]),
                            (6,reads+[{"required_matchers":{},"url":"http://127.0.0.1:29090/api/v1/read"}])]:
        altered=args[:];altered[index]=invalid
        with pytest.raises(ValueError):
            owner.verify_history_only_graph(*altered)


def test_native_retirement_has_no_static_prometheus_dependency():
    target=(ROOT/"systemd/network-v2-r0.target").read_text()
    unit=(ROOT/"systemd/network-v2-prometheus.service").read_text()
    task=(ROOT/"Taskfile.yml").read_text()
    assert all("network-v2-prometheus.service" not in line
               for line in target.splitlines() if line.startswith(("Wants=", "Requires=")))
    assert "WantedBy=network-v2-r0.target" in unit
    assert "enabled network-v2-prometheus.service enabled" in task
    assert "systemctl enable network-v2-prometheus.service" in task


def test_native_status_projection_omits_false_but_not_true():
    # Prometheus v3.17.0 Config.String yaml.Marshal: false FilterExternalLabels
    # is omitted, while loaded true is serialized. The disk config has a
    # different contract (omission defaults true); this is loaded status only.
    owner, expected, pools, targets = _native_target_fixture()
    for row in targets["data"]["activeTargets"]:
        row["health"]="up"
    old_pools={"data":{"scrapePools":[]}}
    old_targets={"data":{"activeTargets":[]}}
    old_rules={"data":{"groups":[]}}
    reads=[{"url":"http://127.0.0.1:29090/api/v1/read",
            "required_matchers":{"job":job},"read_recent":True}
           for job in owner.BRIDGE_JOBS]
    args=[expected,old_pools,old_targets,old_rules,pools,targets,reads]
    assert owner.verify_history_only_graph(*args)==len(expected)
    for value in (True, None, "false", 0, []):
        mutated=[dict(row) for row in reads]
        mutated[0]["filter_external_labels"]=value
        with pytest.raises(ValueError,match="exact historical bridge"):
            owner.verify_history_only_graph(*args[:-1],mutated)
