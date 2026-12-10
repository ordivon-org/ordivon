"""Existing storage-neutral Run and model fixtures, shared across backend tests."""
from __future__ import annotations

from dataclasses import replace

from anc_canonical import canonical_digest
from ordivon_harness.core_contracts import HarnessBoundReference, HarnessPrivacyPolicy, HarnessRunContract
from ordivon_harness.ordivon.agent_bridge import NO_TOOL_AGENT_SURFACE_DIGEST
from ordivon_harness.ordivon.loop import RunBudget
from ordivon_harness.ordivon.model import (
    AgentRunConclusion, AgentTurnRequest, AgentTurnResult,
    ScriptedTurnAdapter, static_provider_request_digest,
)

from ordivon_harness.protocol import (
    HarnessProviderCallFailureReceipt, HarnessRecoveryConsequence, HarnessToolStepIntent,
)
from ordivon_harness.run_state import HarnessRunState

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64
DIGEST_D = "sha256:" + "d" * 64

class FixedClock:
    def __init__(self, value: int = 1_000) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value


class FailIfInvokedAdapter:
    adapter_id = ScriptedTurnAdapter.adapter_id
    model_id = ScriptedTurnAdapter.model_id
    provider_request_digest = static_provider_request_digest

    def __init__(self) -> None:
        self.requests: list[AgentTurnRequest] = []

    def invoke(self, request: AgentTurnRequest) -> AgentTurnResult:
        self.requests.append(request)
        raise AssertionError("durable Provider result should have replayed")


def contract(suffix: str) -> HarnessRunContract:
    return HarnessRunContract(
        harness_run_id=f"harness-run:p0-agent-loop-{suffix}",
        harness_implementation_id="ordivon-harness@0.7.0-dev",
        caller_id="caller:p0-independent-agent-loop",
        caller_run_ref=f"trial:p0-agent-loop-{suffix}",
        objective_ref=HarnessBoundReference(
            f"objective:p0-agent-loop-{suffix}", "objective", DIGEST_A
        ),
        context_refs=(
            HarnessBoundReference(f"context:p0-agent-loop-{suffix}", "context", DIGEST_B),
        ),
        provider_id="provider:scripted",
        adapter_id=ScriptedTurnAdapter.adapter_id,
        requested_model_id=ScriptedTurnAdapter.model_id,
        tool_catalog_digest=NO_TOOL_AGENT_SURFACE_DIGEST,
        tool_grant_digest=canonical_digest(
            {
                "schemaVersion": 1,
                "kind": "ordivon.no-tool-grant",
                "tools": [],
            }
        ),
        budget={
            "maxModelCalls": 2,
            "maxToolCalls": 1,
            "maxWallTimeMs": 10_000,
        },
        completion_contract={"mode": "record"},
        system_manifest_ref=HarnessBoundReference(
            f"system-manifest:p0-agent-loop-{suffix}",
            "system-manifest",
            DIGEST_A,
        ),
        created_at_ms=1_000,
    )


def budget() -> RunBudget:
    return RunBudget(
        max_model_calls=2,
        max_tool_calls=1,
        max_observation_bytes=16_384,
        max_wall_time_ms=10_000,
        max_total_tokens=10_000,
        max_model_retries=1,
    )


def completed_result(suffix: str) -> AgentTurnResult:
    return AgentTurnResult(
        model_call_id=f"model-call:p0-agent-loop-{suffix}",
        model_id=ScriptedTurnAdapter.model_id,
        content="completed",
        tool_calls=(),
        conclusion=AgentRunConclusion(
            status="candidate_completed",
            summary="Independent Agent Loop completed without Host state.",
        ),
        usage={"inputTokens": 12, "outputTokens": 4},
        finish_reason="stop",
        raw_response_digest=canonical_digest({"response": suffix}),
    )


def needs_input_result(suffix: str) -> AgentTurnResult:
    return AgentTurnResult(
        model_call_id=f"model-call:p0-agent-loop-{suffix}",
        model_id=ScriptedTurnAdapter.model_id,
        content="need one bounded answer",
        tool_calls=(),
        conclusion=AgentRunConclusion(
            status="needs_input",
            summary="One bounded caller answer is required.",
        ),
        usage={"inputTokens": 10, "outputTokens": 5},
        finish_reason="stop",
        raw_response_digest=canonical_digest({"response": suffix}),
    )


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


class MutableClock:
    def __init__(self, value: int = 1_000) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value

    def advance(self, milliseconds: int = 1) -> None:
        self.value += milliseconds


def provider_contract() -> HarnessRunContract:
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


def provider_state(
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


def provider_result(suffix: str = "completed") -> AgentTurnResult:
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


def provider_failure(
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
        provider_contract(),
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=False,
        ),
    )


def private_tool_contract():
    return replace(
        provider_contract(),
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=True,
        ),
    )


def observation_intent(run, binding, suffix, *, call_digest, arguments_digest,
                       created_at_ms, client_request_id=None) -> HarnessToolStepIntent:
    """Exact shared read-observation fixture; identities and digest inputs stay explicit."""
    return HarnessToolStepIntent(
        intent_id=f"harness-tool-step-intent:{suffix}",
        harness_run_id=run.harness_run_id,
        assignment_id=binding.assignment_id,
        assignment_generation=binding.assignment_generation,
        assignment_digest=binding.assignment_digest,
        turn_id=f"turn:{suffix}",
        tool_call_id=f"tool-call:{suffix}",
        tool_name="workspace.read",
        tool_call_digest=call_digest,
        runtime_operation="workspace.read",
        runtime_arguments_digest=arguments_digest,
        client_request_id=(f"request:{suffix}" if client_request_id is None else client_request_id),
        recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
        created_at_ms=created_at_ms,
    )
