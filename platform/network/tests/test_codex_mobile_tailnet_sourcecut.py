from __future__ import annotations

import json
import runpy
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CODEX = ROOT / "consumers" / "codex"
MOBILE = ROOT / "consumers" / "mobile-tailnet-exit"


def test_codex_policy_admits_only_bounded_provider_https():
    policy = json.loads((CODEX / "config" / "sing-box.json").read_text())
    ins = policy["inbounds"]
    assert len(ins) == 1
    assert (ins[0]["type"], ins[0]["listen"], ins[0]["listen_port"]) == (
        "http", "127.0.0.1", 19980
    )
    assert len(policy["outbounds"]) == 1
    upstream = policy["outbounds"][0]
    assert (upstream["type"], upstream["server"], upstream["server_port"]) == (
        "http", "10.252.246.2", 19680
    )
    assert policy["route"] == {"rules": [], "final": upstream["tag"]}


def test_codex_relay_and_denial_path_wiring():
    relay = (CODEX / "systemd" / "network-v2-codex-relay.service").read_text()
    proxy = (CODEX / "systemd" / "network-v2-codex-proxy.service").read_text()
    ready = (CODEX / "ready.sh").read_text()
    assert "-l 127.0.0.1:19982" in relay
    assert "127.0.0.1:19980" in relay
    assert "NetworkNamespacePath=/run/netns/nv2-browserless-prod" in proxy
    assert "example.com/" in ready


def test_mobile_tracks_provider_network_identity_and_exit_advertisement():
    runner = (MOBILE / "run.sh").read_text()
    assert "network-v2-gluetun-owned-r1" in runner
    assert 'nsenter -t "$provider_pid" -n' in runner
    assert "--tun=userspace-networking" in runner
    assert "set --advertise-exit-node" in runner
    assert '"/proc/$provider_pid/ns/net" -ef "/proc/$child/ns/net"' in runner
    # Physical namespace identity must not require a Podman inspect every second.
    while_body = runner.split('while kill -0 "$child" 2>/dev/null; do', 1)[1]
    assert "provider_pid)" not in while_body
    assert "podman inspect" not in while_body
    assert "trap cleanup EXIT INT TERM" in runner


def test_mobile_ready_requires_admin_approval_and_upstream():
    ready = (MOBILE / "ready.py").read_text()
    for word in (
        "ADVERTISED_PENDING_ADMIN_APPROVAL",
        "PROVIDER_HEALTH_NOT_READY",
        "NAMESPACE_MISMATCH",
        "network-v2-gluetun-owned-r1",
        "/gluetun-entrypoint",
        "healthcheck",
    ):
        assert word in ready


def test_mobile_convergence_uses_sourcecut_not_external_health_to_select_restart():
    tasks = (MOBILE / "Taskfile.yml").read_text()
    assert "consumer:mobile-tailnet-exit:sourcecut:" in tasks
    assert "consumer:mobile-tailnet-exit:materialize:" in tasks
    assert "consumer:mobile-tailnet-exit:converge:" in tasks
    sourcecut = tasks.split("consumer:mobile-tailnet-exit:sourcecut:", 1)[1].split(
        "consumer:mobile-tailnet-exit:materialize:", 1
    )[0]
    assert "consumer:mobile-tailnet-exit:classify" in sourcecut
    assert "test \"$verdict\" = MATCH" in sourcecut
    classifier = tasks.split("consumer:mobile-tailnet-exit:classify:", 1)[1].split(
        "consumer:mobile-tailnet-exit:sourcecut:", 1
    )[0]
    assert "cmp -s" in classifier
    assert "NeedDaemonReload" in classifier
    assert not any(x in classifier for x in ("curl ", "dig ", "systemctl start ", "systemctl restart "))
    install = tasks.split("consumer:mobile-tailnet-exit:materialize:", 1)[1].split(
        "consumer:mobile-tailnet-exit:converge:", 1
    )[0]
    assert "status:" in install
    assert "consumer:mobile-tailnet-exit:sourcecut" in install
    converge = tasks.split("consumer:mobile-tailnet-exit:converge:", 1)[1].split(
        "consumer:mobile-tailnet-exit:ready:", 1
    )[0]
    assert "systemctl start network-v2-mobile-tailnet-exit.service" in converge
    assert "systemctl restart network-v2-mobile-tailnet-exit.service" in converge
    assert "consumer:mobile-tailnet-exit:sourcecut" in converge
    assert "case \"$verdict\" in" in converge
    assert "MATCH)" in converge and "DRIFT)" in converge
    assert converge.index("systemctl start network-v2-mobile-tailnet-exit.service") < converge.index("systemctl restart network-v2-mobile-tailnet-exit.service")
    assert "consumer:mobile-tailnet-exit:verify" in converge
    assert "network-v2-gluetun-owned.service" not in converge


def test_mobile_sourcecut_classifies_unknown_separately_from_drift():
    tasks = (MOBILE / "Taskfile.yml").read_text()
    assert "consumer:mobile-tailnet-exit:classify:" in tasks
    classify = tasks.split("consumer:mobile-tailnet-exit:classify:", 1)[1].split(
        "consumer:mobile-tailnet-exit:sourcecut:", 1
    )[0]
    assert "UNKNOWN" in classify and "DRIFT" in classify and "MATCH" in classify
    assert "cmp -s" in classify and "case" in classify
    assert "NeedDaemonReload" in classify
    assert "exit 2" in classify
    materialize = tasks.split("consumer:mobile-tailnet-exit:materialize:", 1)[1].split(
        "consumer:mobile-tailnet-exit:converge:", 1
    )[0]
    converge = tasks.split("consumer:mobile-tailnet-exit:converge:", 1)[1].split(
        "consumer:mobile-tailnet-exit:ready:", 1
    )[0]
    # A failed classifier must stop before the first file write or restart.
    assert "consumer:mobile-tailnet-exit:classify" in materialize
    assert "consumer:mobile-tailnet-exit:classify" in converge
    assert "DRIFT)" in converge and "MATCH)" in converge and "*)" in converge
    assert converge.index("consumer:mobile-tailnet-exit:classify") < converge.index(
        "systemctl restart network-v2-mobile-tailnet-exit.service"
    )


def test_mobile_native_readiness_has_bounded_rejoin_and_no_provider_restart():
    tasks = (MOBILE / "Taskfile.yml").read_text()
    assert "consumer:mobile-tailnet-exit:ready:" in tasks
    assert "/usr/bin/timeout" in tasks
    assert "/usr/local/libexec/network-v2/mobile-tailnet-exit-ready" in tasks
    assert "consumer:mobile-tailnet-exit:verify:" in tasks
    assert "- task: consumer:mobile-tailnet-exit:ready" in tasks
    assert "systemctl restart network-v2-gluetun-owned" not in tasks

    # No unqualified persistent-Pod netns migration until native pre-WG
    # fail-closed egress is independently admitted.
    provider = (ROOT / "providers" / "gluetun" / "quadlet"
                / "network-v2-gluetun-owned.container").read_text()
    assert "Pod=" not in provider
    assert "Network=network-v2-gluetun-owned.network" in provider


def test_mobile_systemd_uses_bounded_native_backoff():
    unit = (MOBILE / "systemd" / "network-v2-mobile-tailnet-exit.service").read_text()
    for setting in (
        "Restart=always", "RestartSec=3s", "RestartSteps=5",
        "RestartMaxDelaySec=2min", "BindReadOnlyPaths=",
        "ExecStart=/usr/local/libexec/network-v2/mobile-tailnet-exit-run",
    ):
        assert setting in unit


@pytest.mark.parametrize(
    ("change", "health_exit", "expected_standing"),
    (("", 0, "READY"), ("", 1, "PROVIDER_HEALTH_NOT_READY"),
     ("container", 0, "SNAPSHOT_STALE"), ("provider-start", 0, "SNAPSHOT_STALE"),
     ("daemon-start", 0, "SNAPSHOT_STALE"), ("service-start", 0, "SNAPSHOT_STALE"),
     ("namespace", 0, "SNAPSHOT_STALE"), ("socket", 0, "SNAPSHOT_STALE"),
     ("pid-owner", 0, "SNAPSHOT_UNAVAILABLE"), ("daemon-cgroup", 0, "SNAPSHOT_UNAVAILABLE"),
     ("resolver", 0, "RESOLVER_UNVERIFIED"),
     ("resolver-replaced", 0, "SNAPSHOT_STALE")),
)
def test_mobile_native_health_is_fenced(monkeypatch, capsys, change, health_exit, expected_standing):
    main = runpy.run_path(str(MOBILE / "ready.py"))["main"]
    scope = main.__globals__
    calls = []
    after_health = False
    container_id = "a" * 64

    def fake_run(*args, timeout=8):
        nonlocal after_health
        calls.append(args)

        def result(stdout="", rc=0):
            return subprocess.CompletedProcess(args, rc, stdout, "")

        if args[:2] == ("/usr/bin/systemctl", "show"):
            return result("ActiveState=active\nMainPID=4100\n")
        if args[:3] == ("/usr/bin/podman", "container", "inspect"):
            observed = "b" * 64 if after_health and change == "container" else container_id
            return result(f"{observed} 4101\n")
        if args[:2] == ("/usr/bin/podman", "exec"):
            assert args == ("/usr/bin/podman", "exec", container_id, "/gluetun-entrypoint", "healthcheck")
            after_health = True
            return result(rc=health_exit)
        if args[0] == "/usr/bin/tailscale" and args[2] == "status":
            return result(json.dumps({
                "BackendState": "Running",
                "Self": {"Online": True, "ExitNodeOption": True, "HostName": "test-exit"},
            }))
        if args[0] == "/usr/bin/tailscale" and args[2] == "debug":
            return result(json.dumps({"AdvertiseRoutes": ["0.0.0.0/0", "::/0"]}))
        raise AssertionError(f"unexpected external dependency: {args}")

    def generation(pid):
        component = {4100: "service-start", 4101: "provider-start", 4102: "daemon-start"}[pid]
        return f"boot:{pid}:{'new' if after_health and change == component else 'old'}"

    def resolver_binding(pid):
        assert pid == 4102
        if change == "resolver":
            return None
        return (1, 3 if after_health and change == "resolver-replaced" else 2, 1, 0, 0)

    monkeypatch.setitem(scope, "run", fake_run)
    monkeypatch.setitem(scope, "read_pid", lambda _: 4102)
    monkeypatch.setitem(scope, "daemon_generation", generation)
    monkeypatch.setitem(scope, "netns", lambda pid: "net:[200]" if after_health and change == "namespace" and pid == 4101 else "net:[100]")
    monkeypatch.setitem(scope, "same_systemd_cgroup", lambda *_: change != "daemon-cgroup")
    monkeypatch.setitem(scope, "socket_owner", lambda: (
        4222 if change == "pid-owner" else 4102,
        (1, 3 if after_health and change == "socket" else 2),
    ))
    monkeypatch.setitem(scope, "resolver_binding", resolver_binding)

    result = main()
    report = json.loads(capsys.readouterr().out)
    assert (report["standing"], result) == (expected_standing, 0 if health_exit == 0 and not change else 3)
    assert report["clientPathSLO"]["standing"] == "UNKNOWN"
    if expected_standing == "READY":
        assert report["providerHealth"] == "NATIVE_OK"
        assert report["resolverBinding"] == "MATCH"
        assert report["clientPublicExit"] == "NOT_EVALUATED"
    else:
        assert "providerHealth" not in report
        assert "clientPublicExit" not in report


def test_mobile_external_resolver_identity_rejects_missing_and_stale(tmp_path, monkeypatch):
    import os

    scope = runpy.run_path(str(MOBILE / "ready.py"))["main"].__globals__
    source = tmp_path / "source"
    mounted = tmp_path / "mounted"
    monkeypatch.setitem(scope, "RESOLVER_SOURCE", source)
    monkeypatch.setitem(scope, "RESOLVER_OWNER_UID", os.getuid())
    monkeypatch.setitem(scope, "resolver_destination", lambda _pid: scope["resolver_identity"](mounted)[:2])

    assert scope["resolver_binding"](4102) is None
    source.write_text("test fixture, not resolver policy\n")
    os.link(source, mounted)  # same file identity as a mount, without mount privileges
    assert scope["resolver_binding"](4102) is not None
    source.unlink()
    source.write_text("test fixture, not resolver policy\n")
    assert scope["resolver_binding"](4102) is None  # same bytes, stale inode
    source.unlink()
    source.symlink_to(mounted)
    assert scope["resolver_binding"](4102) is None
    source.unlink()
    os.link(mounted, source)
    source.chmod(0o666)
    assert scope["resolver_binding"](4102) is None



def test_mobile_control_socket_peer_is_kernel_observed(tmp_path, monkeypatch):
    import os
    import socket

    observe = runpy.run_path(str(MOBILE / "ready.py"))["socket_owner"]
    path = tmp_path / "local.sock"
    monkeypatch.setitem(observe.__globals__, "SOCKET", path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        listener.listen()
        peer, identity = observe()
    assert peer == os.getpid()
    assert identity == (path.stat().st_dev, path.stat().st_ino)


def test_mobile_resolver_prerequisite_is_classified_without_writes(tmp_path, monkeypatch):
    import os

    verify = runpy.run_path(str(MOBILE / "ready.py"))["verify_resolver_source"]
    source = tmp_path / "operator-provisioned"
    monkeypatch.setitem(verify.__globals__, "RESOLVER_SOURCE", source)
    monkeypatch.setitem(verify.__globals__, "RESOLVER_OWNER_UID", os.getuid())
    assert verify() == 2 and not source.exists()
    source.write_text("owner fixture\n")
    assert verify() == 0
    source.chmod(0o666)
    assert verify() == 2
    tasks = (MOBILE / "Taskfile.yml").read_text()
    assert "ready.py --verify-resolver-source || unknown" in tasks
    verify_task = tasks.split("  consumer:mobile-tailnet-exit:verify:", 1)[1]
    assert "- task: consumer:mobile-tailnet-exit:sourcecut" in verify_task


def test_missing_mobile_receipt_is_independent_of_ready(capsys):
    emit = runpy.run_path(str(MOBILE / "ready.py"))["emit"]
    for standing, expected in (("READY", 0), ("SERVICE_INACTIVE", 3)):
        assert emit(standing) == expected
        report = json.loads(capsys.readouterr().out)
        assert report["clientPathSLO"]["standing"] == "UNKNOWN"
        assert report["transportQuality"]["activeIOSPaths"] == []


@pytest.mark.parametrize("channel", ["client-path-slo", "transport-quality"])
def test_mobile_receipt_requires_bound_scope_peer_exit_and_generation(monkeypatch, tmp_path, channel):
    project = runpy.run_path(str(MOBILE / "ready.py"))["receipt_observation"]
    monkeypatch.setitem(project.__globals__, "RUNTIME", tmp_path)
    status = {"Self": {"ID": "exit"}, "Peer": {"key": {"OS": "iOS", "ID": "tablet"}}}
    receipt = {"scope": channel, "exitNodeId": "exit", "peerId": "tablet",
               "providerNamespace": "ns", "daemonGeneration": "gen",
               "observedAt": 100, "compliant": True}
    path = tmp_path / f"{channel}.json"
    for change, expected in (({}, "PASS"), ({"compliant": False}, "FAIL"),
                             ({"scope": "another-channel"}, "UNKNOWN"),
                             ({"exitNodeId": "other-exit"}, "UNKNOWN"),
                             ({"peerId": "other"}, "UNKNOWN"),
                             ({"providerNamespace": "old"}, "UNKNOWN"),
                             ({"daemonGeneration": "old"}, "UNKNOWN"),
                             ({"observedAt": 10}, "PASS"),
                             ({"observedAt": 9}, "UNKNOWN"),
                             ({"observedAt": 101}, "UNKNOWN"),
                             ({"compliant": 1}, "UNKNOWN")):
        path.write_text(json.dumps(receipt | change))
        assert project(channel, status, "ns", "gen", 100)["standing"] == expected
    path.write_text(json.dumps(receipt))
    path.chmod(0o666)
    assert project(channel, status, "ns", "gen", 100)["standing"] == "UNKNOWN"
    real_path = tmp_path / "other.json"
    path.rename(real_path)
    real_path.chmod(0o600)
    path.symlink_to(real_path)
    assert project(channel, status, "ns", "gen", 100)["standing"] == "UNKNOWN"
