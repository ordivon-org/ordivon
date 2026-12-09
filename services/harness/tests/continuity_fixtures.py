"""Storage-neutral Harness continuity test data shared by native and legacy fixtures."""
from __future__ import annotations

from dataclasses import replace

from anc_canonical import canonical_digest
from ordivon_harness.core_contracts import (
    HarnessBoundReference, HarnessPrivacyPolicy, HarnessRunContract,
)
from ordivon_harness.ordivon.model import AgentRunConclusion, AgentTurnResult
from ordivon_harness.protocol import HarnessProviderCallFailureReceipt
from ordivon_harness.run_state import HarnessRunState


DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64
DIGEST_D = "sha256:" + "d" * 64


class MutableClock:
    def __init__(self, value: int = 1_000) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value

    def advance(self, milliseconds: int = 1) -> None:
        self.value += milliseconds


def contract() -> HarnessRunContract:
    return HarnessRunContract(
        harness_run_id="harness-run:p0-provider-001",
        harness_implementation_id="ordivon-harness@0.7.0-dev",
        caller_id="caller:provider-store-test",
        caller_run_ref="trial:p0-provider-001",
        objective_ref=HarnessBoundReference("objective:p0-provider-001", "objective", DIGEST_A),
        context_refs=(HarnessBoundReference("context:p0-provider-001", "context", DIGEST_B),),
        provider_id="provider:scripted",
        adapter_id="adapter:scripted-v1",
        requested_model_id="model:scripted",
        tool_catalog_digest=DIGEST_C,
        tool_grant_digest=DIGEST_D,
        budget={
            "maxModelCalls": 4,
            "maxToolCalls": 4,
            "maxObservationBytes": 65_536,
            "maxWallTimeMs": 30_000,
            "maxModelRetries": 2,
        },
        completion_contract={"mode": "record"},
        system_manifest_ref=HarnessBoundReference(
            "system-manifest:p0-provider-001", "system-manifest", DIGEST_A
        ),
        created_at_ms=1_000,
    )


def state(
    *,
    elapsed: int = 0,
    wall_time_ms: int = 30_000,
    retries: int = 2,
) -> HarnessRunState:
    return HarnessRunState(
        messages=({"role": "user", "content": "provider continuity"},),
        observations=(),
        remaining_budget={
            "modelCalls": 4,
            "toolCalls": 4,
            "observationBytes": 65_536,
            "wallTimeMs": wall_time_ms,
            "modelRetries": retries,
        },
        requested_model_id="model:scripted",
        effective_model_id=None,
        active_elapsed_ms=elapsed,
    )


def result(suffix: str = "completed") -> AgentTurnResult:
    return AgentTurnResult(
        model_call_id=f"model-call:p0-provider:{suffix}",
        model_id="model:scripted",
        content=None,
        tool_calls=(),
        conclusion=AgentRunConclusion(
            status="candidate_completed",
            summary="Independent Provider Call completed.",
        ),
        usage={"inputTokens": 10, "outputTokens": 5},
        finish_reason="stop",
        raw_response_digest=canonical_digest({"result": suffix}),
    )


def failure(
    provider_call_id: str,
    request_digest: str,
    provider_request_digest: str,
    *,
    safety: str,
    suffix: str,
) -> HarnessProviderCallFailureReceipt:
    return HarnessProviderCallFailureReceipt(
        provider_call_id=provider_call_id,
        request_digest=request_digest,
        provider_request_digest=provider_request_digest,
        failure_code="provider_transport_failed",
        dispatch_safety=safety,
        detail=f"fixture Provider failure: {suffix}",
    )


def private_contract():
    return replace(
        contract(),
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=False,
        ),
    )


def private_tool_contract():
    return replace(
        contract(),
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=True,
        ),
    )
