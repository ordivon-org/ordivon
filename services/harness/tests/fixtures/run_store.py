"""Storage-neutral run store test fixtures; shared by native consumers."""

from __future__ import annotations


from ordivon_harness.core_contracts import (
    HarnessBoundReference,
    HarnessRunContract,
)

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64
DIGEST_D = "sha256:" + "d" * 64


def run_contract(
    *,
    run_id: str = "harness-run:p0-store-001",
    caller_ref: str = "trial:p0-store-001",
) -> HarnessRunContract:
    return HarnessRunContract(
        harness_run_id=run_id,
        harness_implementation_id="ordivon-harness@0.7.0-dev",
        caller_id="caller:standalone-test",
        caller_run_ref=caller_ref,
        objective_ref=HarnessBoundReference("objective:p0-store-001", "objective", DIGEST_A),
        context_refs=(HarnessBoundReference("context:p0-store-001", "context", DIGEST_B),),
        provider_id="provider:scripted",
        adapter_id="adapter:scripted-v1",
        requested_model_id="model:scripted",
        tool_catalog_digest=DIGEST_C,
        tool_grant_digest=DIGEST_D,
        budget={"maxModelCalls": 2, "maxToolCalls": 1},
        completion_contract={"mode": "record"},
        system_manifest_ref=HarnessBoundReference(
            "system-manifest:p0-store-001", "system-manifest", DIGEST_A
        ),
        created_at_ms=1_000,
    )
