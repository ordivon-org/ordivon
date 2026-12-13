"""Explicit read-only confirmation: actual second observations, never disguised effects."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any

import pytest
from mcp import Client

from ordivon_gateway.contracts import ReadinessCheck
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService


def runtime(target: str, *, configured: Any = True, available: Any = True) -> dict:
    return {
        "schemaVersion": 1,
        "node": {"nodeId": "test-native"},
        "targets": [{"target": target, "configured": configured, "available": available}],
    }


class SequencedOwners:
    def __init__(self, observations: dict[str, list[dict | Exception]]) -> None:
        self.observations = observations
        self.calls: list[tuple[str, str, dict]] = []

    def is_configured(self, owner_id: str) -> bool:
        return owner_id in self.observations

    def configuration_error(self, owner_id: str) -> str | None:
        return None if self.is_configured(owner_id) else "owner endpoint missing"

    async def call_tool(self, owner_id: str, tool_name: str, arguments: dict) -> dict:
        assert tool_name in {"runtime.describe", "host.status"}
        self.calls.append((owner_id, tool_name, dict(arguments)))
        queued = self.observations[owner_id]
        item = queued.pop(0)
        if isinstance(item, Exception):
            raise item
        return dict(item)


def probe(service: GatewayService, capability: str, *, confirm: bool):
    return asyncio.run(
        service.capability_inquire(
            capability=capability,
            verify_read_only=confirm,
        )
    )


# (local completion ticks, Owner availability, admissible readiness). Eight ticks per read.
# Model synchronous response decoding: the loop clock advances before timers can run.
_COMPLETIONS = {
    "before-ready": (7, True, "ready"),
    "before-not-ready": (7, False, "not_ready"),
    "at-deadline": (8, True, "unknown"),
    "late-ready": (9, True, "unknown"),
    "late-not-ready": (9, False, "unknown"),
}


@pytest.mark.parametrize("first", _COMPLETIONS)
@pytest.mark.parametrize("second", _COMPLETIONS)
def test_confirmation_uses_only_each_rounds_timely_evidence(first, second, monkeypatch):
    async def scenario():
        loop = asyncio.get_running_loop()
        now = loop.time()
        rows = [_COMPLETIONS[first], _COMPLETIONS[second]]
        ticks = iter(row[0] for row in rows)

        class LocalDecode(SequencedOwners):
            async def call_tool(self, owner_id, tool_name, arguments):
                nonlocal now
                response = await super().call_tool(owner_id, tool_name, arguments)
                now += next(ticks)
                return response

        responses = []
        for _, available, _ in rows:
            item = runtime("windows_native", available=available)
            item["targets"][0]["windowsContexts"] = [
                {"identity": "service", "privilege": "limited"}
            ]
            responses.append(item)
        owners = LocalDecode({"runtime.windows": responses})
        service = GatewayService(owners, projection_timeout_seconds=8)
        with monkeypatch.context() as scoped:
            scoped.setattr(loop, "time", lambda: now)
            result = await service.capability_inquire(
                capability="execution.windows", verify_read_only=True
            )

        a, b = (row[2] for row in rows)
        verification = result.verification
        assert verification is not None
        assert (verification.initial_readiness_state, result.readiness_state) == (a, b)
        if a != b:
            expected_verdict = "changed_observation"
        elif b == "unknown":
            expected_verdict = "still_unresolved"
        else:
            expected_verdict = "same_owner_observation_stable"
        assert verification.verdict == expected_verdict
        (receipt,) = verification.receipts
        assert receipt.outcome == ("no_result" if b == "unknown" else "result_observed")
        assert (receipt.first_payload_digest is not None) is (a != "unknown")
        assert (receipt.latest_payload_digest is not None) is (b != "unknown")
        assert owners.calls == [("runtime.windows", "runtime.describe", {"schemaVersion": 1})] * 2

    asyncio.run(scenario())


def test_default_does_one_status_read_and_has_no_confirmation() -> None:
    owners = SequencedOwners({"runtime.linux": [runtime("local_linux"), runtime("local_linux")]})
    result = probe(GatewayService(owners), "execution.linux", confirm=False)
    assert result.verification is None
    assert result.readiness_state == "ready"
    assert owners.calls == [("runtime.linux", "runtime.describe", {"schemaVersion": 1})]


def test_one_explicit_readonly_recheck_recovers_initial_timeout_and_retains_both() -> None:
    owners = SequencedOwners(
        {"runtime.windows": [TimeoutError("first call lost"), runtime("windows_native")]}
    )
    result = probe(GatewayService(owners), "execution.windows", confirm=True)
    assert result.readiness_state == "ready"
    evidence = result.verification
    assert evidence is not None
    assert evidence.initial_readiness_state == "unknown"
    assert evidence.verdict == "changed_observation"
    assert evidence.receipts[0].outcome == "result_observed"
    assert evidence.receipts[0].execution_state == "attempted_read_only"
    assert any(
        item.predicate == "owner.status_observed"
        and item.previous_states == ["unobserved"]
        and item.current_states == ["supported"]
        for item in evidence.fact_changes
    )
    assert any(
        f.predicate == "owner.status_observed" and f.state == "unobserved"
        for f in evidence.initial_inquiry.facts
    )
    assert Counter(call[1] for call in owners.calls) == {"runtime.describe": 2}
    assert all(call[2] == {"schemaVersion": 1} for call in owners.calls)


def test_raw_owner_json_witness_changes_even_when_legacy_projection_is_identical() -> None:
    first = runtime("local_linux")
    last = runtime("local_linux")
    # These are opaque Owner fields, never part of Gateway's public readiness
    # projection. They still deserve a digest-level change signal.
    first["opaqueNativeDiagnostic"] = {"detail": "first-internal-tag"}
    last["opaqueNativeDiagnostic"] = {"detail": "changed-internal-tag"}
    owners = SequencedOwners({"runtime.linux": [first, last]})
    result = probe(GatewayService(owners), "execution.linux", confirm=True)
    verified = result.verification
    assert verified is not None
    assert verified.verdict == "same_owner_observation_stable"
    assert verified.initial_projection_digest == verified.latest_projection_digest
    assert verified.fact_changes == []
    assert any(
        f.predicate == "gateway.raw_owner_payload_changed"
        and f.state == "supported"
        and f.source == "gateway.two_owner_status_sha256_witnesses"
        for f in result.inquiry.facts
    )
    assert any("raw Owner status JSON differs" in q for q in result.inquiry.unresolved_questions)
    receipt = verified.receipts[0]
    assert receipt.first_payload_digest != receipt.latest_payload_digest
    assert receipt.first_payload_digest.startswith("sha256:")
    assert receipt.latest_payload_digest.startswith("sha256:")
    payload = result.model_dump_json()
    assert "first-internal-tag" not in payload
    assert "changed-internal-tag" not in payload
    assert result.inquiry.observations[0].payload_digest == receipt.latest_payload_digest
    assert verified.initial_inquiry.observations[0].payload_digest == receipt.first_payload_digest


def test_owner_timestamp_only_drift_is_not_relabelled_as_capability_regression() -> None:
    first = runtime("local_linux")
    latest = runtime("local_linux")
    first["observedAtMs"] = 100
    latest["observedAtMs"] = 101
    owners = SequencedOwners({"runtime.linux": [first, latest]})
    result = probe(GatewayService(owners), "execution.linux", confirm=True)
    assert result.readiness_state == "ready"
    verified = result.verification
    assert verified is not None
    assert verified.verdict == "same_owner_observation_stable"
    assert verified.fact_changes == []
    assert any(
        f.predicate == "gateway.raw_owner_payload_changed" and f.state == "supported"
        for f in result.inquiry.facts
    )
    assert any("cause/impact are unclassified" in q for q in result.inquiry.unresolved_questions)
    assert any(
        f.predicate == "owner.physical_job_spawned" and f.state == "unobserved"
        for f in result.inquiry.facts
    )
    assert any(
        "owner.physical_job_spawned" in question for question in result.inquiry.unresolved_questions
    )
    assert len(owners.calls) == 2


def test_two_timeouts_are_unresolved_not_certified_offline() -> None:
    owners = SequencedOwners(
        {
            "runtime.windows": [
                TimeoutError("first"),
                TimeoutError("second"),
            ]
        }
    )
    result = probe(GatewayService(owners), "execution.windows", confirm=True)
    verification = result.verification
    assert verification is not None
    assert result.readiness_state == "unknown"
    assert verification.verdict == "still_unresolved"
    assert verification.receipts[0].outcome == "no_result"
    assert verification.receipts[0].first_payload_digest is None
    assert verification.receipts[0].latest_payload_digest is None
    assert verification.initial_readiness_state == "unknown"
    assert len(owners.calls) == 2


def test_same_owner_repeated_ready_status_does_not_claim_physical_job_started() -> None:
    owners = SequencedOwners(
        {
            "runtime.linux": [
                runtime("local_linux"),
                runtime("local_linux"),
            ]
        }
    )
    result = probe(GatewayService(owners), "execution.linux", confirm=True)
    verified = result.verification
    assert verified is not None
    assert verified.verdict == "same_owner_observation_stable"
    assert verified.fact_changes == []
    assert verified.initial_projection_digest == verified.latest_projection_digest
    assert "same_owner" in verified.receipts[0].evidence_source
    assert any(
        f.predicate == "owner.physical_job_spawned" and f.state == "unobserved"
        for f in result.inquiry.facts
    )
    assert all(name == "runtime.describe" for _, name, _ in owners.calls)


def test_first_ready_second_malformed_status_is_regression_not_success() -> None:
    owners = SequencedOwners(
        {
            "runtime.windows": [
                runtime("windows_native"),
                runtime("windows_native", configured="true"),
            ]
        }
    )
    result = probe(GatewayService(owners), "execution.windows", confirm=True)
    assert result.readiness_state == "unknown"
    verification = result.verification
    assert verification is not None
    assert verification.initial_readiness_state == "ready"
    assert verification.verdict == "changed_observation"
    assert verification.receipts[0].outcome == "invalid_result"
    assert any(
        c.predicate == "owner.target_configured:windows_native" and c.current_states == ["invalid"]
        for c in verification.fact_changes
    )


def test_artifact_probes_each_natural_owner_once_per_round_and_never_reads_artifacts() -> None:
    owners = SequencedOwners(
        {
            "runtime.linux": [runtime("local_linux"), runtime("local_linux")],
            "runtime.windows": [TimeoutError("offline?"), runtime("windows_native")],
        }
    )
    result = probe(GatewayService(owners), "artifact.runtime", confirm=True)
    assert result.readiness_state == "ready"
    verification = result.verification
    assert verification is not None
    assert verification.verdict == "changed_observation"
    assert [row.owner_id for row in verification.receipts] == ["runtime.linux", "runtime.windows"]
    assert all(row.action == "runtime.describe" for row in verification.receipts)
    assert Counter((owner, name) for owner, name, _ in owners.calls) == {
        ("runtime.linux", "runtime.describe"): 2,
        ("runtime.windows", "runtime.describe"): 2,
    }
    assert any(
        f.predicate == "artifact.bytes_retrievable" and f.state == "unobserved"
        for f in result.inquiry.facts
    )


def test_no_configured_owner_never_calls_remote_status_even_under_confirmation() -> None:
    owners = SequencedOwners({})
    result = probe(GatewayService(owners), "execution.linux", confirm=True)
    assert result.verification is not None
    assert result.verification.receipts[0].outcome == "skipped_unconfigured"
    assert result.verification.receipts[0].execution_state == "not_executed"
    assert result.verification.verdict == "no_qualified_probe"
    assert owners.calls == []


def test_host_recheck_is_status_only_and_never_claims_work_authorized() -> None:
    host = {"schemaVersion": 3, "kind": "ordivon.host-status"}
    owners = SequencedOwners({"host": [host, host]})
    result = probe(GatewayService(owners), "continuity.external", confirm=True)
    assert result.readiness_state == "ready"
    assert result.verification is not None
    assert result.verification.receipts[0].action == "host.status"
    assert owners.calls == [("host", "host.status", {"detail": "summary"})] * 2
    assert any(
        "host.specific_work_read_authorized" in question
        for question in result.inquiry.unresolved_questions
    )
    assert any(
        row.predicate == "host.specific_work_read_authorized" and row.state == "unobserved"
        for row in result.inquiry.facts
    )


def test_research_has_no_owner_status_probe_and_no_effect_or_fake_receipt() -> None:
    owners = SequencedOwners({})
    result = probe(GatewayService(owners), "research.statistical.analysis", confirm=True)
    assert result.verification is not None
    assert result.verification.verdict == "no_qualified_probe"
    assert result.verification.receipts == []
    assert result.verification.initial_inquiry == result.inquiry
    assert owners.calls == []


def test_release_recheck_keeps_unobserved_security_grant_and_receipt() -> None:
    result = runtime("local_linux")
    result["node"] = {"nodeId": "linux-pg", "native": True, "platform": "linux"}
    result["structuredReleaseConfigured"] = True
    owners = SequencedOwners({"runtime.linux": [result, result]})
    value = probe(GatewayService(owners), "runtime.release.linux", confirm=True)
    assert value.verification is not None
    assert len(owners.calls) == 2
    assert all(call[1] == "runtime.describe" for call in owners.calls)
    for predicate in (
        "verified_principal_effect_permission",
        "runtime_release_admission_and_receipt",
    ):
        assert any(
            f.predicate == predicate and f.state == "unobserved" for f in value.inquiry.facts
        )


@pytest.mark.parametrize("not_bool", [None, "true", 1, [], {}])
def test_verification_requires_exact_boolean_not_python_truthiness(not_bool: Any) -> None:
    owners = SequencedOwners({"runtime.linux": [runtime("local_linux"), runtime("local_linux")]})
    with pytest.raises(Exception, match="verifyReadOnly"):
        asyncio.run(
            GatewayService(owners).capability_inquire(
                capability="execution.linux", verify_read_only=not_bool
            )
        )
    assert owners.calls == []


def test_real_native_sdk_inquire_confirm_is_typed_and_never_spawns_a_job() -> None:
    async def scenario() -> None:
        owners = SequencedOwners(
            {"runtime.linux": [runtime("local_linux"), runtime("local_linux")]}
        )
        async with Client(build_server(GatewayService(owners)), raise_exceptions=True) as client:
            result = await client.call_tool(
                "capability.inquire",
                {
                    "capability": "execution.linux",
                    "verifyReadOnly": True,
                },
            )
            assert not result.is_error
            content = result.structured_content
            assert content["readiness_state"] == "ready"
            assert content["verification"]["verdict"] == "same_owner_observation_stable"
            assert (
                content["verification"]["receipts"][0]["execution_state"] == "attempted_read_only"
            )
            assert len(owners.calls) == 2
            assert set(action for _, action, _ in owners.calls) == {"runtime.describe"}

    asyncio.run(scenario())


def test_received_noncanonical_status_is_not_stable_qualified_evidence() -> None:
    first = runtime("local_linux")
    second = runtime("local_linux")
    second["opaqueNativeDiagnostic"] = float("nan")
    owners = SequencedOwners({"runtime.linux": [first, second]})
    result = probe(GatewayService(owners), "execution.linux", confirm=True)
    assert result.verification is not None
    assert result.verification.receipts[0].outcome == "invalid_result"
    assert result.verification.verdict != "same_owner_observation_stable"
    assert any(
        f.predicate == "owner.status_payload_canonicalizable" and f.state == "invalid"
        for f in result.inquiry.facts
    )
    assert any("cannot be bound to a JSON digest" in q for q in result.inquiry.unresolved_questions)
    assert any(
        check.action == "runtime.describe"
        and check.expected_evidence == "Canonicalizable native status JSON"
        for check in result.inquiry.next_checks
    )
    assert len(owners.calls) == 2


def test_same_missing_predicate_survives_for_each_artifact_owner() -> None:
    owners = SequencedOwners({})
    item = asyncio.run(GatewayService(owners).capability_inquire(capability="artifact.runtime"))
    for owner in ("runtime.linux", "runtime.windows"):
        assert any(
            q.startswith(f"{owner}: owner.status_observed ")
            for q in item.inquiry.unresolved_questions
        )
    assert owners.calls == []


@pytest.mark.parametrize(
    ("capability", "expected"),
    [
        ("execution.linux", {"workspace.exec": "submission", "execution.get": "receipt"}),
        (
            "runtime.release.linux",
            {
                "inspect_installed_tools_list": "configuration",
                "inspect_current_security_decision": "authorization",
                "runtime.release.get": "receipt",
            },
        ),
        (
            "artifact.runtime",
            {"artifact.read": "artifact", "inspect_owner_configuration": "configuration"},
        ),
        ("continuity.external", {"work.get": "resource"}),
        (
            "research.statistical.analysis",
            {
                "capability.resolve": "binding",
                "verify_domain_evidence": "acceptance",
            },
        ),
    ],
)
def test_next_check_distinguishes_evidence_from_authority_without_invocation(capability, expected):
    owners = SequencedOwners(
        {
            "runtime.linux": [runtime("local_linux")],
            "host": [{"schemaVersion": 3, "kind": "ordivon.host-status"}],
        }
    )
    item = asyncio.run(GatewayService(owners).capability_inquire(capability=capability))
    checks = item.inquiry.next_checks
    assert expected.items() <= {c.action: c.purpose for c in checks}.items()
    for c in checks:
        assert c.execution_state == "proposed_not_executed"
        assert (c.effect == "read_only") == (c.purpose in {"configuration", "status", "inspection"})
    assert all(tool in {"host.status", "runtime.describe"} for _, tool, _ in owners.calls)


def test_proposal_round_trip_cannot_relabel_an_effect_as_a_read():
    proposal = dict(
        owner_id="runtime.linux",
        action="workspace.exec",
        direction="forward",
        expected_evidence="Job",
    )
    check = ReadinessCheck.model_validate(proposal)
    assert ReadinessCheck.model_validate(check.model_dump()) == check
    for change in (
        {"purpose": "receipt"},
        {"effect": "read_only"},
        {"action": "unclassified"},
        {"execution_state": "authorized"},
    ):
        with pytest.raises(ValueError):
            ReadinessCheck.model_validate(proposal | change)


def test_sdk_inquiry_erases_prose_and_binds_protocol_reads_without_calling_advice():
    async def scenario():
        owners = SequencedOwners(
            {"runtime.linux": [runtime("local_linux") | {"structuredReleaseConfigured": True}]}
        )
        async with Client(build_server(GatewayService(owners)), raise_exceptions=True) as client:
            reply = await client.call_tool(
                "capability.inquire", {"capability": "runtime.release.linux"}
            )
            inquiry = reply.structured_content["inquiry"]
            checks = inquiry["next_checks"]
            for check in checks:
                check.pop("expected_evidence", None)
            assert {c["purpose"]: c.get("predicate") for c in checks} == {
                "configuration": "installed_gateway_release_tool",
                "authorization": "verified_principal_effect_permission",
                "receipt": "runtime_release_admission_and_receipt",
            }
            probes = [c["probe"] for c in checks if c["probe"] is not None]
            assert probes == [{"server": "gateway", "method": "tools/list", "params": {}}]
            listed = await client.list_tools(**probes[0]["params"])
            assert {"runtime.release.apply", "runtime.release.get"} <= {
                t.name for t in listed.tools
            }
            assert all(
                c["action"] not in {t.name for t in listed.tools} for c in checks if c["probe"]
            )
            assert all(c["execution_state"] == "proposed_not_executed" for c in checks)
            assert owners.calls == [("runtime.linux", "runtime.describe", {"schemaVersion": 1})]

    asyncio.run(scenario())


def test_artifact_status_recheck_keeps_owner_and_rejects_unbound_or_relabelled_requests():
    from ordivon_gateway.contracts import ReadinessInquiry

    owners = SequencedOwners({"runtime.windows": [TimeoutError()]})
    item = asyncio.run(GatewayService(owners).capability_inquire(capability="artifact.runtime"))
    wire = item.inquiry.model_dump(mode="json")
    reads = [c for c in wire["next_checks"] if c["effect"] == "read_only"]
    probes = [c.get("probe") for c in reads if c.get("probe")]
    assert len(reads) == 2
    assert probes == [
        {
            "server": "runtime.windows",
            "method": "tools/call",
            "params": {
                "name": "runtime.describe",
                "arguments": {"schemaVersion": 1},
            },
        }
    ]
    assert owners.calls == [("runtime.windows", "runtime.describe", {"schemaVersion": 1})]
    status = next(c for c in reads if c["probe"])
    assert status["predicate"] == "owner.status_observed"
    assert ReadinessInquiry.model_validate(wire) == item.inquiry
    for change in (
        {"owner_id": "runtime.linux", "probe": probes[0] | {"server": "runtime.linux"}},
        {"predicate": "gateway.owner_endpoint_qualified"},
        {"probe": probes[0] | {"server": "runtime.linux"}},
        {"direction": "forward"},
        {"request": {"schemaVersion": True}},
        {"request": {"schemaVersion": 1.0}},
        {"request": {"schemaVersion": 1, "extra": False}},
        {"request": None},
        {"probe": None},
    ):
        with pytest.raises(ValueError):
            ReadinessInquiry.model_validate(wire | {"next_checks": [status | change]})


def test_confirmation_cannot_be_smuggled_into_advice_or_an_effect():
    for action in ("inspect_owner_configuration", "workspace.exec", "execution.get"):
        with pytest.raises(ValueError):
            ReadinessCheck.model_validate(
                dict(
                    owner_id="runtime.linux",
                    direction="reverse" if action == "execution.get" else "forward",
                    action=action,
                    request={"schemaVersion": 1},
                    expected_evidence="",
                )
            )


def test_sdk_probe_schema_excludes_cross_server_and_noncanonical_requests():
    from jsonschema import Draft202012Validator

    async def scenario():
        owners = SequencedOwners({"host": [TimeoutError()], "runtime.linux": [TimeoutError()]})
        async with Client(build_server(GatewayService(owners)), raise_exceptions=True) as client:
            tools = (await client.list_tools()).tools
            tool = next(t for t in tools if t.name == "capability.inquire")
            schema = tool.model_dump(mode="json", by_alias=True)["outputSchema"]
            validator = Draft202012Validator(schema)
            for capability, wrong_server in (
                ("execution.linux", "host"),
                ("continuity.external", "runtime.windows"),
            ):
                result = await client.call_tool("capability.inquire", {"capability": capability})
                wire = result.structured_content
                checks = wire["inquiry"]["next_checks"]
                (call,) = (c["probe"] for c in checks if c["probe"] is not None)
                assert (
                    call["server"],
                    call["params"]["name"],
                    call["params"]["arguments"],
                ) == owners.calls[-1]
                validator.validate(wire)
                saved = call.copy()
                for change in (
                    {"server": wrong_server},
                    {"params": saved["params"] | {"arguments": {}}},
                    {"params": saved["params"] | {"arguments": {"schemaVersion": True}}},
                    {
                        "params": saved["params"]
                        | {"arguments": saved["params"]["arguments"] | {"extra": 0}}
                    },
                    {"params": saved["params"] | {"name": "job.observe"}},
                ):
                    call.update(change)
                    assert not validator.is_valid(wire), change
                    call.update(saved)
            assert len(owners.calls) == 2

    asyncio.run(scenario())


def test_host_recheck_uses_actual_read_route_and_cannot_switch_to_write_endpoint():
    from ordivon_gateway.contracts import ReadinessInquiry

    class SplitHost(SequencedOwners):
        def has_route(self, owner_id):
            return owner_id == "host.read"

    owners = SplitHost({"host.read": [TimeoutError()]})
    item = asyncio.run(GatewayService(owners).capability_inquire(capability="continuity.external"))
    wire = item.inquiry.model_dump(mode="json")
    (call,) = (c["probe"] for c in wire["next_checks"] if c["probe"] is not None)
    assert (call["server"], call["params"]["name"], call["params"]["arguments"]) == owners.calls[0]
    assert call["server"] == "host.read"
    call["server"] = "host"
    with pytest.raises(ValueError):
        ReadinessInquiry.model_validate(wire)


@pytest.mark.parametrize("suffix", ["linux", "windows", "harness"])
def test_timeout_keeps_the_authenticated_runtime_route(suffix):
    owner = f"runtime.{suffix}"
    owners = SequencedOwners({owner: [TimeoutError()]})
    item = asyncio.run(GatewayService(owners).capability_inquire(capability=f"execution.{suffix}"))
    (probe,) = (c.probe for c in item.inquiry.next_checks if c.probe)
    assert probe.server == item.owner_id == owner
    assert owners.calls == [(probe.server, probe.params.name, probe.params.arguments)]


def test_sdk_single_owner_binding_tracks_both_status_samples_and_receipts():
    from copy import deepcopy

    from jsonschema import Draft202012Validator

    from ordivon_gateway.contracts import CapabilityInquiryProjection

    async def scenario():
        owners = SequencedOwners(
            {
                "runtime.linux": [runtime("local_linux")] * 4,
                "runtime.windows": [runtime("windows_native")] * 2,
            }
        )
        async with Client(build_server(GatewayService(owners)), raise_exceptions=True) as client:
            tool = next(
                t for t in (await client.list_tools()).tools if t.name == "capability.inquire"
            )
            schema = Draft202012Validator(tool.output_schema)

            async def inquire(capability):
                result = await client.call_tool(
                    tool.name, {"capability": capability, "verifyReadOnly": True}
                )
                data = result.structured_content
                schema.validate(data)
                CapabilityInquiryProjection.model_validate(data)
                return data

            def reject(data):
                assert not schema.is_valid(data)
                with pytest.raises(ValueError):
                    CapabilityInquiryProjection.model_validate(data)

            linux = await inquire("execution.linux")
            changed = deepcopy(linux)
            changed["capability"] = "execution.windows"
            changed["owner_id"] = "runtime.windows"
            for field in ("facts", "next_checks"):
                for row in changed["inquiry"][field]:
                    row["owner_id"] = "runtime.windows"
            reject(changed)
            for previous in (False, True):
                for field in ("facts", "next_checks"):
                    changed = deepcopy(linux)
                    page = (
                        changed["verification"]["initial_inquiry"]
                        if previous
                        else changed["inquiry"]
                    )
                    page[field][0]["owner_id"] = "runtime.windows"
                    reject(changed)
                changed = deepcopy(linux)
                page = (
                    changed["verification"]["initial_inquiry"] if previous else changed["inquiry"]
                )
                page["observations"] = []
                reject(changed)
                for patch in (
                    {"owner_id": "runtime.windows"},
                    {"server": "runtime.harness"},
                    {"tool_name": "host.status"},
                ):
                    changed = deepcopy(linux)
                    page = (
                        changed["verification"]["initial_inquiry"]
                        if previous
                        else changed["inquiry"]
                    )
                    page["observations"][0].update(patch)
                    reject(changed)
            for patch in ({"owner_id": "runtime.windows"}, {"action": "host.status"}):
                changed = deepcopy(linux)
                changed["verification"]["receipts"][0].update(patch)
                reject(changed)

            multi = await inquire("artifact.runtime")
            assert {w["owner_id"] for w in multi["inquiry"]["observations"]} == {
                "runtime.linux",
                "runtime.windows",
            }

    asyncio.run(scenario())
