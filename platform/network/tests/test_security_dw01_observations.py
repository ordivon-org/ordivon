import importlib.util
import inspect
import json
import subprocess
from pathlib import Path

import pytest

NETWORK = Path(__file__).resolve().parents[1]
SCRIPT = NETWORK / "scripts" / "export_dw01_observations.py"
spec = importlib.util.spec_from_file_location("export_dw01_observations", SCRIPT)
bridge = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(bridge)


def authority():
    return {
        "schemaVersion": 1,
        "kind": "ordivon.network-v2.model-provider-egress",
        "listen": {"host": "127.0.0.1", "port": 19881, "protocol": "http"},
        "directFallback": False,
        "allowedHttpsDomains": ["api.example.test"],
        "sensitiveMaterial": "NEVER-EMIT-SECRET",
    }


def git(repo, *args):
    return subprocess.run(
        ["/usr/bin/git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def source(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    network = repo / "platform" / "network"
    path = network / "consumers" / "model-provider" / "config" / "authority.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(authority()), encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", "platform/network/consumers/model-provider/config/authority.json")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "test snapshot")
    monkeypatch.setattr(bridge, "NETWORK_ROOT", network)
    return repo, network, path


def collect(source, *, probe=False):
    return bridge.collect_network_dw01_input(
        consumer="model-provider",
        case_ref="case:network-security:test",
        epoch_ref="epoch:test",
        probe=probe,
    )


def bind(value):
    from ordivon_security_v2.subject_exposure import (
        build_subject_exposure_snapshot_from_dict,
    )
    return build_subject_exposure_snapshot_from_dict(value)


def test_unprobed_input_is_unknown_and_cannot_gain_security_acceptance(source, monkeypatch):
    monkeypatch.setattr(bridge, "probe_loopback", lambda *_: pytest.fail("unexpected probe"))
    value = collect(source)
    result = bind(value)
    assert value["exposureObservations"][0]["reachability"] == "UNKNOWN"
    assert result["mechanicalBindingStanding"] == "CURRENTNESS_UNKNOWN"
    assert result["reachableSurfaceIds"] == []
    assert result["domainAcceptanceEstablished"] is False


def test_active_loopback_observation_uses_actual_probe_result(source, monkeypatch):
    invocations = []

    def probe(host, port):
        invocations.append((host, port))
        return "REACHABLE"

    monkeypatch.setattr(bridge, "probe_loopback", probe)
    value = collect(source, probe=True)
    result = bind(value)
    assert invocations == [("127.0.0.1", 19881)]
    assert result["mechanicalBindingStanding"] == "COMPLETE"
    assert result["reachableSurfaceIds"] == ["model-provider:loopback-listener"]
    assert result["domainAcceptanceEstablished"] is False
    assert "not-vpn-health" in result["nonClaims"]
    assert "not-service-readiness" in result["nonClaims"]


def test_cannot_inject_sha_timestamp_or_reachability_into_live_collector():
    args = inspect.signature(bridge.collect_network_dw01_input).parameters
    assert "source_revision" not in args
    assert "observed_at" not in args
    assert "reachability" not in args
    assert "network_root" not in args


def test_uncommitted_mutation_cannot_claim_git_head_identity(source):
    source[2].write_text(json.dumps({**authority(), "directFallback": True}))
    with pytest.raises(ValueError, match="Git"):
        collect(source)


def test_committed_config_drift_invalidates_snapshot(source):
    first = bind(collect(source))
    source[2].write_text(json.dumps({**authority(), "directFallback": True}))
    git(source[0], "add", ".")
    git(source[0], "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "changed")
    second = bind(collect(source))
    assert first["snapshotDigest"] != second["snapshotDigest"]
    assert first["identityObservations"][0]["identityRef"] != second["identityObservations"][0]["identityRef"]


def test_secret_and_destination_are_not_projected_or_hashed(source):
    first = collect(source)
    payload = json.dumps(first)
    assert "NEVER-EMIT-SECRET" not in payload
    assert "api.example.test" not in payload
    source[2].write_text(json.dumps({**authority(), "sensitiveMaterial": "DIFFERENT-SECRET"}))
    git(source[0], "add", ".")
    git(source[0], "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "only sensitive field changed")
    second = collect(source)
    assert first["identityObservations"][1]["identityRef"] == second["identityObservations"][1]["identityRef"]
    assert bind(first)["snapshotDigest"] != bind(second)["snapshotDigest"]


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.2", "example.com"])
def test_only_literal_loopback(host, source):
    cfg = authority()
    cfg["listen"]["host"] = host
    source[2].write_text(json.dumps(cfg))
    git(source[0], "add", ".")
    git(source[0], "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "endpoint change")
    with pytest.raises(ValueError, match="loopback"):
        collect(source, probe=True)


@pytest.mark.parametrize("port", [0, -1, 65536, "19881", True])
def test_invalid_port_rejected(port, source):
    cfg = authority()
    cfg["listen"]["port"] = port
    source[2].write_text(json.dumps(cfg))
    git(source[0], "add", ".")
    git(source[0], "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "port change")
    with pytest.raises(ValueError, match="port"):
        collect(source)


@pytest.mark.parametrize("kind", ["ordivon.network-v2.claude-egress",
    "ordivon.network-v2.model-provider-forged"])
def test_exact_kind_only(kind, source):
    cfg = authority()
    cfg["kind"] = kind
    source[2].write_text(json.dumps(cfg))
    git(source[0], "add", ".")
    git(source[0], "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "kind change")
    with pytest.raises(ValueError, match="identity"):
        collect(source)


def test_udp_only_port_rejected(source):
    cfg = authority()
    cfg["listen"]["protocol"] = "udp"
    source[2].write_text(json.dumps(cfg))
    git(source[0], "add", ".")
    git(source[0], "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "protocol change")
    with pytest.raises(ValueError, match="protocol"):
        collect(source)


def test_probe_refusal_and_timeout(source, monkeypatch):
    import socket

    def refused(*_args, **_kwargs):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(socket, "create_connection", refused)
    assert bridge.probe_loopback("127.0.0.1", 19881) == "UNREACHABLE"

    def timeout(*_args, **_kwargs):
        raise TimeoutError("timeout")

    monkeypatch.setattr(socket, "create_connection", timeout)
    assert bridge.probe_loopback("127.0.0.1", 19881) == "UNKNOWN"
    assert bind(collect(source, probe=True))["mechanicalBindingStanding"] == "CURRENTNESS_UNKNOWN"


def test_no_unknown_consumer_or_path_traversal(source):
    with pytest.raises(ValueError, match="consumer"):
        bridge.collect_network_dw01_input(
            consumer="../secret",
            case_ref="case:x", epoch_ref="epoch:x",
        )
    with pytest.raises(ValueError, match="consumer"):
        bridge.collect_network_dw01_input(
            consumer="forged-consumer",
            case_ref="case:x", epoch_ref="epoch:x",
        )
