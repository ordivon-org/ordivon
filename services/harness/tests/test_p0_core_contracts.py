from __future__ import annotations

from dataclasses import replace
from types import MappingProxyType
from pathlib import Path
import unittest

from anc_canonical import canonical_digest

from ordivon_harness.api import RunBudget
from ordivon_harness.core_contracts import (
    HarnessBoundReference,
    HarnessPrivacyPolicy,
    HarnessRunContract,
)

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64
DIGEST_D = "sha256:" + "d" * 64


def contract() -> HarnessRunContract:
    return HarnessRunContract(
        harness_run_id="harness-run:p0-core-001",
        harness_implementation_id="ordivon-harness@0.7.0-dev",
        caller_id="caller:standalone-test",
        caller_run_ref="trial:p0-core-001",
        objective_ref=HarnessBoundReference("objective:p0-core-001", "objective", DIGEST_A),
        context_refs=(HarnessBoundReference("context:p0-core-001", "context", DIGEST_B),),
        provider_id="provider:scripted",
        adapter_id="adapter:scripted-v1",
        requested_model_id="model:scripted",
        tool_catalog_digest=DIGEST_C,
        tool_grant_digest=DIGEST_D,
        budget={"maxModelCalls": 2, "maxToolCalls": 1},
        completion_contract={"mode": "record", "verifierRef": "verifier:test"},
        system_manifest_ref=HarnessBoundReference(
            "system-manifest:p0-core-001", "system-manifest", DIGEST_A
        ),
        created_at_ms=10_000,
        source_refs=(HarnessBoundReference("source:repository", "git", DIGEST_B),),
        privacy=HarnessPrivacyPolicy(),
        deadline_ms=20_000,
    )


class HarnessCoreContractTests(unittest.TestCase):
    def test_round_trip_and_digest_are_deterministic(self) -> None:
        value = contract()
        self.assertEqual(HarnessRunContract.from_dict(value.to_dict()), value)
        self.assertEqual(HarnessRunContract.from_dict(value.to_dict()).digest, value.digest)
        self.assertTrue(value.digest.startswith("sha256:"))

    def test_schema_version_requires_exact_integer_representation(self) -> None:
        current = contract().to_dict()
        malformed_v2 = dict(current)
        malformed_v2["schemaVersion"] = 2.0
        with self.assertRaisesRegex(ValueError, "version or kind"):
            HarnessRunContract.from_dict(malformed_v2)

        legacy = dict(current)
        legacy["schemaVersion"] = 1
        legacy["correlation"] = {"traceparent": None, "tracestate": None, "links": []}
        for alias in (1.0, True):
            with self.subTest(alias=alias):
                malformed_v1 = dict(legacy)
                malformed_v1["schemaVersion"] = alias
                with self.assertRaisesRegex(ValueError, "version or kind"):
                    HarnessRunContract.from_dict(malformed_v1)

        for alias in (1.0, 2.0, True):
            with self.subTest(constructor_alias=alias):
                with self.assertRaisesRegex(ValueError, "schema version"):
                    replace(contract(), _schema_version=alias)  # type: ignore[arg-type]


    def test_no_tool_budget_may_bind_zero_tool_calls(self) -> None:
        value = RunBudget(
            max_model_calls=2,
            max_tool_calls=0,
            max_observation_bytes=4_096,
            max_wall_time_ms=60_000,
            max_total_tokens=16_384,
        )
        self.assertEqual(value.to_contract_dict()["maxToolCalls"], 0)
        self.assertEqual(
            RunBudget.from_contract_dict(value.to_contract_dict()).max_tool_calls,
            0,
        )
        with self.assertRaisesRegex(ValueError, "Tool Call budget must be non-negative"):
            RunBudget(2, -1, 4_096, 60_000)


    def test_structured_completion_schema_is_validated_and_deeply_snapshotted(self) -> None:
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"choice": {"type": "string", "enum": ["a"]}},
            "required": ["choice"],
        }
        value = replace(
            contract(),
            completion_contract={
                "mode": "structured-result-v1",
                "resultKind": "test-choice",
                "resultSchema": schema,
            },
        )
        digest = value.digest
        schema["properties"]["choice"]["enum"].append("b")
        self.assertEqual(value.digest, digest)
        exported = value.to_dict()
        self.assertEqual(
            exported["completionContract"]["resultSchema"]["properties"]["choice"]["enum"],
            ["a"],
        )
        with self.assertRaises(TypeError):
            value.completion_contract["resultSchema"]["properties"]["choice"] = {}  # type: ignore[index]
        with self.assertRaisesRegex(ValueError, "resultSchema must be an object"):
            replace(
                contract(),
                completion_contract={
                    "mode": "structured-result-v1",
                    "resultSchema": ["not", "an", "object"],
                },
            )

    def test_contract_is_caller_neutral(self) -> None:
        rendered = str(contract().to_dict()).lower()
        for forbidden in (
            "taskprojection",
            "streamrevision",
            "hostlease",
            "hoststorage",
            "hostextension",
            "runtimecredential",
            "providersecret",
        ):
            self.assertNotIn(forbidden, rendered)

    def test_authority_maps_are_deeply_snapshotted_and_immutable(self) -> None:
        original_budget = {
            "maxModelCalls": 2,
            "maxToolCalls": 1,
            "limits": {"maxTokens": 100},
            "phases": [{"name": "primary", "calls": 1}],
        }
        original_completion = {"mode": "record"}
        run_contract = HarnessRunContract(
            harness_run_id="harness-run:p0-core-immutable",
            harness_implementation_id="ordivon-harness@test",
            caller_id="caller:p0-core",
            caller_run_ref="trial:p0-core-immutable",
            objective_ref=HarnessBoundReference("objective:p0-core-immutable", "objective", DIGEST_A),
            context_refs=(HarnessBoundReference("context:p0-core-immutable", "context", DIGEST_B),),
            provider_id="provider:fixture",
            adapter_id="adapter:fixture",
            requested_model_id="model:fixture",
            tool_catalog_digest=DIGEST_A,
            tool_grant_digest=DIGEST_B,
            budget=original_budget,
            completion_contract=original_completion,
            system_manifest_ref=HarnessBoundReference(
                "system-manifest:p0-core-immutable", "system-manifest", DIGEST_A
            ),
            created_at_ms=1,
        )
        digest = run_contract.digest
        original_budget["maxModelCalls"] = 99
        original_budget["limits"]["maxTokens"] = 999  # type: ignore[index]
        original_budget["phases"][0]["calls"] = 9  # type: ignore[index]
        original_completion["mode"] = "changed"
        self.assertEqual(run_contract.budget["maxModelCalls"], 2)
        self.assertEqual(run_contract.budget["limits"]["maxTokens"], 100)  # type: ignore[index]
        self.assertEqual(run_contract.budget["phases"][0]["calls"], 1)  # type: ignore[index]
        self.assertEqual(run_contract.completion_contract["mode"], "record")
        self.assertEqual(run_contract.digest, digest)
        with self.assertRaises(TypeError):
            run_contract.budget["maxModelCalls"] = 99  # type: ignore[index]
        with self.assertRaises(TypeError):
            run_contract.budget["limits"]["maxTokens"] = 999  # type: ignore[index]
        with self.assertRaises(TypeError):
            run_contract.completion_contract["mode"] = "changed"  # type: ignore[index]
        exported = run_contract.to_dict()
        exported["budget"]["maxModelCalls"] = 77
        exported["budget"]["limits"]["maxTokens"] = 777  # type: ignore[index]
        exported["budget"]["phases"][0]["calls"] = 7  # type: ignore[index]
        exported["completionContract"]["mode"] = "export-mutated"
        self.assertEqual(run_contract.budget["limits"]["maxTokens"], 100)  # type: ignore[index]
        self.assertEqual(run_contract.budget["phases"][0]["calls"], 1)  # type: ignore[index]
        self.assertEqual(run_contract.digest, digest)

    def test_nested_budget_cannot_change_admitted_identity(self) -> None:
        # The core contract admits JSON, even where the production RunBudget
        # restricts the actual executable budget to flat integer limits.
        budget = {"maxModelCalls": 2, "futureBudget": {"limits": [1, 2]}}
        value = replace(contract(), budget=budget)
        exact = value.to_dict()
        digest = canonical_digest(exact)
        budget["futureBudget"]["limits"].append(3)
        self.assertEqual(value.digest, digest)
        exported = value.to_dict()
        exported["budget"]["futureBudget"]["limits"].append(4)
        self.assertEqual(value.to_dict(), exact)
        self.assertEqual(value.digest, digest)
        with self.assertRaises(TypeError):
            value.budget["futureBudget"]["limits"] = []  # type: ignore[index]

    def test_structured_contract_rebind_preserves_admitted_wire_identity(self) -> None:
        raw = contract().to_dict()
        raw["completionContract"] = {
            "mode": "structured-result-v1",
            "resultKind": "test-choice",
            "resultSchema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"choice": {"type": "string", "enum": ["a"]}},
                "required": ["choice"],
            },
        }
        for version in (1, 2):
            with self.subTest(version=version):
                wire = dict(raw, schemaVersion=version)
                if version == 1:
                    wire["correlation"] = {"traceparent": None, "tracestate": None, "links": []}
                admitted = HarnessRunContract.from_dict(wire)
                rebound = replace(admitted)
                self.assertEqual(rebound.to_dict(), wire)
                self.assertEqual(rebound.digest, canonical_digest(wire))
                self.assertEqual(admitted.digest, rebound.digest)

    def test_reference_collections_are_snapshotted_at_construction(self) -> None:
        base = contract()
        for field in ("context_refs", "source_refs", "prior_artifact_refs"):
            with self.subTest(field=field):
                refs = list(getattr(base, field))
                value = replace(base, **{field: refs})
                refs.append(HarnessBoundReference("context:other", "context", DIGEST_A))
                self.assertEqual(value.digest, base.digest)
                self.assertIsInstance(getattr(value, field), tuple)

    def test_raw_json_still_rejects_non_json_values_and_keys(self) -> None:
        for bad in ({"nested": {1: "bad"}}, {"nested": (1, 2)}, {"nested": 1.0}):
            with self.subTest(bad=bad), self.assertRaises((TypeError, ValueError)):
                replace(contract(), budget=bad)
            raw = contract().to_dict()
            raw["budget"] = bad
            with self.subTest(wire=bad), self.assertRaises((TypeError, ValueError)):
                HarnessRunContract.from_dict(raw)
        with self.assertRaises((TypeError, ValueError)):
            replace(contract(), budget=MappingProxyType({1: "invalid"}))

    def test_direct_privacy_admission_has_same_boolean_domain_as_wire(self) -> None:
        for bad in ("false", "true", 0, 1, None, []):
            for flag, wire_name in (
                ("allow_model_content", "allowModelContent"),
                ("allow_tool_content", "allowToolContent"),
            ):
                with self.subTest(flag=flag, bad=bad):
                    raw = {
                        "contentPolicy": "bounded-private-content",
                        "allowModelContent": False,
                        "allowToolContent": False,
                        wire_name: bad,
                    }
                    with self.assertRaises(ValueError):
                        HarnessPrivacyPolicy.from_dict(raw)
                    with self.assertRaises(ValueError):
                        HarnessPrivacyPolicy(
                            content_policy="bounded-private-content", **{flag: bad}
                        )

    def test_direct_time_admission_has_same_integer_domain_as_wire(self) -> None:
        for field, wire_name in (
            ("created_at_ms", "createdAtMs"),
            ("deadline_ms", "deadlineMs"),
        ):
            for bad in (True, False, 20000.0):
                with self.subTest(field=field, bad=bad):
                    base = replace(contract(), created_at_ms=0, deadline_ms=20000)
                    raw = base.to_dict()
                    raw[wire_name] = bad
                    with self.assertRaises(ValueError):
                        HarnessRunContract.from_dict(raw)
                    with self.assertRaises(ValueError):
                        replace(base, **{field: bad})

    def test_exact_decode_rejects_host_projection_injection(self) -> None:
        value = contract().to_dict()
        value["taskProjection"] = {"revision": 9}
        with self.assertRaisesRegex(ValueError, "fields differ"):
            HarnessRunContract.from_dict(value)

    def test_metadata_only_policy_rejects_content_capture(self) -> None:
        with self.assertRaisesRegex(ValueError, "metadata-only"):
            HarnessPrivacyPolicy(
                content_policy="metadata-only",
                allow_model_content=True,
            )

    def test_current_contract_v2_excludes_transport_correlation(self) -> None:
        value = contract().to_dict()
        self.assertEqual(value["schemaVersion"], 2)
        self.assertNotIn("correlation", value)

    def test_legacy_v1_correlation_round_trips_without_digest_drift(self) -> None:
        raw = contract().to_dict()
        raw["schemaVersion"] = 1
        raw["correlation"] = {
            "traceparent": "00-11111111111111111111111111111111-2222222222222222-01",
            "tracestate": "vendor=value",
            "links": [],
        }
        decoded = HarnessRunContract.from_dict(raw)
        self.assertEqual(decoded.to_dict(), raw)
        self.assertEqual(decoded.digest, canonical_digest(raw))

    def test_legacy_v1_trace_context_rejects_zero_identity(self) -> None:
        raw = contract().to_dict()
        raw["schemaVersion"] = 1
        raw["correlation"] = {
            "traceparent": "00-00000000000000000000000000000000-2222222222222222-01",
            "tracestate": None,
            "links": [],
        }
        with self.assertRaisesRegex(ValueError, "zero"):
            HarnessRunContract.from_dict(raw)

    def test_new_core_modules_do_not_import_host(self) -> None:
        root = Path(__file__).resolve().parents[1] / "src" / "ordivon_harness"
        for name in ("core_contracts.py", "store.py", "sqlite_store.py"):
            source = (root / name).read_text(encoding="utf-8")
            self.assertNotIn("ordivon_host", source)
            self.assertNotIn("_host_compat", source)


if __name__ == "__main__":
    unittest.main()
