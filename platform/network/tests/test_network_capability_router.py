import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "network_capability_router.py"
spec = importlib.util.spec_from_file_location("network_capability_router", SCRIPT)
mod = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(mod)


def fake(readiness_by_route):
    def probe(route):
        standing = readiness_by_route.get(route["routeId"], "READY")
        return {"ready": standing == "READY", "standing": standing}
    return probe


def request(**overrides):
    value = {
        "schemaVersion": 1,
        "requestId": "req-1",
        "requiredFeatures": ["linux"],
        "preferredFeatures": [],
    }
    value.update(overrides)
    return value


def test_policy_has_semantic_provider_egress_and_no_browserless_route_identity():
    policy = mod.load_policy()
    route = next(r for r in policy["routes"] if r["routeId"] == "provider-egress-v1")
    assert route["providerProfileId"] == "surfshark:th-bkk"
    assert "provider-egress" in route["provides"]
    assert "browserless" not in route["routeId"]


def test_selects_ready_route_by_preference_then_priority():
    result = mod.plan(
        request(preferredFeatures=["provider-egress"]),
        readiness_provider=fake({
            "direct-linux-v1": "READY",
            "provider-egress-v1": "READY",
            "isolated-tun-v1": "QUALIFICATION_STALE",
        }),
    )
    assert result["standing"] == "SELECTED_ROUTE"
    assert result["selectedRoute"]["routeId"] == "provider-egress-v1"


def test_required_provider_profile_selects_exact_provider_route():
    result = mod.plan(
        request(requiredFeatures=["linux", "provider-egress"], providerProfileId="surfshark:th-bkk"),
        readiness_provider=fake({"provider-egress-v1": "READY"}),
    )
    assert result["selectedRoute"]["routeId"] == "provider-egress-v1"


def test_holds_when_only_compatible_route_is_not_ready():
    result = mod.plan(
        request(requiredFeatures=["linux", "full-ip", "quic"]),
        readiness_provider=fake({"isolated-tun-v1": "QUALIFICATION_STALE"}),
    )
    assert result["standing"] == "HOLD_NO_READY_ROUTE"
    assert result["selectedRoute"] is None
    assert result["candidates"][0]["readiness"]["standing"] == "QUALIFICATION_STALE"


def test_stale_kernel_qualification_is_not_promoted_to_ready(tmp_path, monkeypatch):
    evidence = {
        "platformEvidence": {"kernelRelease": "old-kernel"},
        "generic": {"udpQuicIsolatedTun": "PASS", "netnsTopology": "PASS"},
    }
    p = tmp_path / "evidence.json"
    p.write_text(json.dumps(evidence))
    monkeypatch.setattr(mod, "NETWORK_ROOT", tmp_path)
    monkeypatch.setattr(
        mod,
        "_verify_local_evidence",
        lambda _path: {"valid": True, "standing": "CURRENT_COMMITTED"},
    )
    route = {
        "readiness": {
            "kind": "evidence-current-kernel",
            "evidencePath": "evidence.json",
            "requiredClaims": {
                "generic.udpQuicIsolatedTun": "PASS",
                "generic.netnsTopology": "PASS",
            },
        }
    }
    result = mod.probe_route(route, current_kernel="new-kernel")
    assert result["ready"] is False
    assert result["standing"] == "QUALIFICATION_STALE"
    assert result["claimsSatisfied"] is True


def test_unknown_features_are_rejected():
    try:
        mod.plan(request(requiredFeatures=["not-a-network-feature"]), readiness_provider=fake({}))
    except ValueError as exc:
        assert "unknown network routing features" in str(exc)
    else:
        raise AssertionError("unknown feature was accepted")


def test_plan_is_projection_only():
    result = mod.plan(request(), readiness_provider=fake({
        "direct-linux-v1": "READY",
        "provider-egress-v1": "READY",
        "isolated-tun-v1": "QUALIFICATION_STALE",
    }))
    assert "plan-is-not-network-authority" in result["nonClaims"]
    assert "plan-does-not-mutate-network-state" in result["nonClaims"]


def test_windows_real_chrome_projection_is_catalogued_as_network_only_route():
    policy = mod.load_policy()
    route = next(r for r in policy["routes"] if r["routeId"] == "windows-real-chrome-projected-v1")
    assert route["providerProfileId"] == "surfshark:th-bkk"
    assert set(["windows", "cross-os", "browser-egress", "provider-egress", "fail-closed"]).issubset(route["provides"])
    assert "browser-control" not in route["provides"]


def test_matching_kernel_and_claims_cannot_override_invalid_evidence(tmp_path, monkeypatch):
    evidence = {
        "platformEvidence": {"kernelRelease": "same-kernel"},
        "generic": {"udpQuicIsolatedTun": "PASS", "netnsTopology": "PASS"},
    }
    p = tmp_path / "evidence.json"
    p.write_text(json.dumps(evidence))
    monkeypatch.setattr(mod, "NETWORK_ROOT", tmp_path)
    monkeypatch.setattr(
        mod,
        "_verify_local_evidence",
        lambda _path: {"valid": False, "standing": "EVIDENCE_NOT_COMMITTED"},
        raising=False,
    )
    route = {
        "readiness": {
            "kind": "evidence-current-kernel",
            "evidencePath": "evidence.json",
            "requiredClaims": {
                "generic.udpQuicIsolatedTun": "PASS",
                "generic.netnsTopology": "PASS",
            },
        }
    }
    result = mod.probe_route(route, current_kernel="same-kernel")
    assert result["ready"] is False
    assert result["standing"] == "QUALIFICATION_EVIDENCE_INVALID"


def test_matching_kernel_and_claims_require_verified_evidence(tmp_path, monkeypatch):
    evidence = {
        "platformEvidence": {"kernelRelease": "same-kernel"},
        "generic": {"udpQuicIsolatedTun": "PASS", "netnsTopology": "PASS"},
    }
    p = tmp_path / "evidence.json"
    p.write_text(json.dumps(evidence))
    monkeypatch.setattr(mod, "NETWORK_ROOT", tmp_path)
    monkeypatch.setattr(
        mod,
        "_verify_local_evidence",
        lambda _path: {"valid": True, "standing": "CURRENT_COMMITTED"},
        raising=False,
    )
    route = {
        "readiness": {
            "kind": "evidence-current-kernel",
            "evidencePath": "evidence.json",
            "requiredClaims": {
                "generic.udpQuicIsolatedTun": "PASS",
                "generic.netnsTopology": "PASS",
            },
        }
    }
    result = mod.probe_route(route, current_kernel="same-kernel")
    assert result["ready"] is True
    assert result["standing"] == "READY"
    assert result["evidenceStanding"] == "CURRENT_COMMITTED"


def test_direct_route_uses_source_bound_owner_readiness():
    policy = mod.load_policy()
    route = next(r for r in policy["routes"] if r["routeId"] == "direct-linux-v1")
    readiness = route["readiness"]

    assert readiness["kind"] == "command-json"
    assert readiness["command"] == "/usr/local/libexec/network-v2/direct-linux-ready"
    assert readiness["sourcePath"] == "scripts/direct-linux-ready.sh"
    assert readiness["expectedKind"] == "ordivon.network-v2.direct-linux-readiness"
    assert readiness["expectedStanding"] == "READY"


def test_command_json_rejects_installed_source_drift(tmp_path, monkeypatch):
    source = tmp_path / "scripts" / "ready.sh"
    source.parent.mkdir(parents=True)
    source.write_text("#!/bin/sh\necho source\n")
    installed = tmp_path / "installed-ready"
    installed.write_text("#!/bin/sh\necho installed\n")
    installed.chmod(0o755)

    monkeypatch.setattr(mod, "NETWORK_ROOT", tmp_path)
    route = {
        "readiness": {
            "kind": "command-json",
            "command": str(installed),
            "sourcePath": "scripts/ready.sh",
            "expectedKind": "example.readiness",
            "expectedStanding": "READY",
        }
    }
    result = mod.probe_route(route)
    assert result["ready"] is False
    assert result["standing"] == "READINESS_SOURCE_DRIFT"


def test_provider_route_uses_source_bound_owner_readiness():
    policy = mod.load_policy()
    route = next(r for r in policy["routes"] if r["routeId"] == "provider-egress-v1")
    readiness = route["readiness"]

    assert readiness["kind"] == "command-json"
    assert readiness["command"] == "/usr/local/libexec/network-v2/browserless-provider-carrier-ready"
    assert readiness["sourcePath"] == "consumers/browserless/provider-carrier-ready.sh"
    assert readiness["expectedKind"] == "ordivon.network-v2.shared-provider-readiness"
    assert readiness["expectedStanding"] == "READY"


def test_readiness_probe_exception_isolated_to_candidate_and_healthy_route_can_win():
    policy = {
        "schemaVersion": 1,
        "policyDigest": "sha256:test",
        "features": ["linux"],
        "routes": [
            {"routeId": "bad", "priority": 1, "provides": ["linux"], "providerProfileId": None, "readiness": {"kind": "x"}},
            {"routeId": "good", "priority": 2, "provides": ["linux"], "providerProfileId": None, "readiness": {"kind": "x"}},
        ],
    }

    def probe(route):
        if route["routeId"] == "bad":
            raise PermissionError("bounded test failure")
        return {"ready": True, "standing": "READY"}

    result = mod.plan(request(requiredFeatures=["linux"]), policy=policy, readiness_provider=probe)

    assert result["standing"] == "SELECTED_ROUTE"
    assert result["selectedRoute"]["routeId"] == "good"
    bad = next(c for c in result["candidates"] if c["routeId"] == "bad")
    assert bad["readiness"] == {
        "ready": False,
        "standing": "READINESS_PROBE_ERROR",
        "errorType": "PermissionError",
    }


def test_explicit_route_probe_exception_becomes_hold_not_router_exception():
    policy = {
        "schemaVersion": 1,
        "policyDigest": "sha256:test",
        "features": ["linux"],
        "routes": [
            {"routeId": "bad", "priority": 1, "provides": ["linux"], "providerProfileId": None, "readiness": {"kind": "x"}},
        ],
    }

    def probe(_route):
        raise TimeoutError("bounded test failure")

    result = mod.plan(
        request(requiredFeatures=["linux"], explicitRouteId="bad"),
        policy=policy,
        readiness_provider=probe,
    )

    assert result["standing"] == "HOLD_NO_READY_ROUTE"
    assert result["selectedRoute"] is None
    assert result["candidates"][0]["readiness"] == {
        "ready": False,
        "standing": "READINESS_PROBE_ERROR",
        "errorType": "TimeoutError",
    }


def test_windows_projected_route_uses_source_bound_owner_readiness():
    policy = mod.load_policy()
    route = next(r for r in policy["routes"] if r["routeId"] == "windows-real-chrome-projected-v1")
    readiness = route["readiness"]

    assert readiness["kind"] == "command-json"
    assert readiness["command"] == "/usr/local/libexec/network-v2/windows-real-chrome-ready"
    assert readiness["sourcePath"] == "consumers/windows-real-chrome/ready.sh"
    assert readiness["expectedKind"] == "ordivon.network-v2.windows-real-chrome-readiness"
    assert readiness["expectedStanding"] == "READY"


def test_windows_projected_route_requires_provider_route_ready():
    policy = mod.load_policy()
    route = next(r for r in policy["routes"] if r["routeId"] == "windows-real-chrome-projected-v1")
    assert route["requiresReadyRoutes"] == ["provider-egress-v1"]


def test_route_dependency_not_ready_holds_outer_route():
    policy = {
        "schemaVersion": 1,
        "policyDigest": "sha256:test",
        "routes": [
            {
                "routeId": "provider",
                "priority": 10,
                "providerProfileId": "p",
                "provides": ["linux", "provider-egress"],
                "readiness": {"kind": "x"},
            },
            {
                "routeId": "outer",
                "priority": 20,
                "providerProfileId": "p",
                "provides": ["windows", "provider-egress"],
                "requiresReadyRoutes": ["provider"],
                "readiness": {"kind": "x"},
            },
        ],
    }

    def probe(route):
        if route["routeId"] == "provider":
            return {"ready": False, "standing": "READINESS_SOURCE_DRIFT"}
        return {"ready": True, "standing": "READY"}

    result = mod.plan(
        request(
            requiredFeatures=["windows", "provider-egress"],
            providerProfileId="p",
            explicitRouteId="outer",
        ),
        policy=policy,
        readiness_provider=probe,
    )

    assert result["standing"] == "HOLD_NO_READY_ROUTE"
    readiness = result["candidates"][0]["readiness"]
    assert readiness["ready"] is False
    assert readiness["standing"] == "DEPENDENCY_ROUTE_NOT_READY"
    assert readiness["dependencies"] == [
        {
            "routeId": "provider",
            "ready": False,
            "standing": "READINESS_SOURCE_DRIFT",
        }
    ]


def test_route_dependency_ready_allows_outer_route():
    policy = {
        "schemaVersion": 1,
        "policyDigest": "sha256:test",
        "routes": [
            {
                "routeId": "provider",
                "priority": 10,
                "providerProfileId": "p",
                "provides": ["linux", "provider-egress"],
                "readiness": {"kind": "x"},
            },
            {
                "routeId": "outer",
                "priority": 20,
                "providerProfileId": "p",
                "provides": ["windows", "provider-egress"],
                "requiresReadyRoutes": ["provider"],
                "readiness": {"kind": "x"},
            },
        ],
    }

    def probe(_route):
        return {"ready": True, "standing": "READY"}

    result = mod.plan(
        request(
            requiredFeatures=["windows", "provider-egress"],
            providerProfileId="p",
            explicitRouteId="outer",
        ),
        policy=policy,
        readiness_provider=probe,
    )

    assert result["standing"] == "SELECTED_ROUTE"
    readiness = result["selectedRoute"]["readiness"]
    assert readiness["ready"] is True
    assert readiness["standing"] == "READY"
    assert readiness["dependencies"] == [
        {"routeId": "provider", "ready": True, "standing": "READY"}
    ]


def test_load_policy_rejects_unknown_readiness_dependency(tmp_path):
    policy = {
        "schemaVersion": 1,
        "kind": "ordivon.network-v2.route-policy",
        "routes": [
            {
                "routeId": "outer",
                "priority": 1,
                "providerProfileId": None,
                "provides": ["linux"],
                "requiresReadyRoutes": ["missing"],
                "readiness": {"kind": "x"},
            }
        ],
    }
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match="unknown readiness dependency"):
        mod.load_policy(path)


def test_load_policy_rejects_readiness_dependency_cycle(tmp_path):
    policy = {
        "schemaVersion": 1,
        "kind": "ordivon.network-v2.route-policy",
        "routes": [
            {
                "routeId": "a",
                "priority": 1,
                "providerProfileId": None,
                "provides": ["linux"],
                "requiresReadyRoutes": ["b"],
                "readiness": {"kind": "x"},
            },
            {
                "routeId": "b",
                "priority": 2,
                "providerProfileId": None,
                "provides": ["linux"],
                "requiresReadyRoutes": ["a"],
                "readiness": {"kind": "x"},
            },
        ],
    }
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match="dependency cycle"):
        mod.load_policy(path)
