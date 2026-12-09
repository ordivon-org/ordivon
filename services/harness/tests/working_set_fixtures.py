"""Working-set scenario inputs shared by native Store and cognition tests."""
from __future__ import annotations

from dataclasses import replace

from anc_canonical import canonical_digest
from ordivon_harness.core_contracts import HarnessPrivacyPolicy
from ordivon_harness.ordivon.loop import RunBudget
from ordivon_harness.ordivon.model import AgentTurnResult, ScriptedTurnAdapter
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from ordivon_harness.working_view import (
    AgentWorkingSetTransitionProposal, HarnessWorkingSetPin,
    HarnessWorkingSetSpec, HarnessWorkingViewSource,
)
from tests.run_fixtures import contract

def private_agent_contract(suffix: str):
    return replace(
        contract(suffix),
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=False,
        ),
    )


def cognition_budget() -> RunBudget:
    return RunBudget(
        max_model_calls=2,
        max_tool_calls=0,
        max_observation_bytes=16_384,
        max_wall_time_ms=10_000,
        max_total_tokens=10_000,
        max_model_retries=1,
    )


def cognition_contract(suffix: str):
    current = private_agent_contract(suffix)
    claimed = dict(current.budget)
    claimed["maxToolCalls"] = 0
    return replace(current, budget=claimed)


def transition_result(proposal: AgentWorkingSetTransitionProposal) -> AgentTurnResult:
    return AgentTurnResult(
        model_call_id="model-call:pc13-transition",
        model_id=ScriptedTurnAdapter.model_id,
        content="replace my Working View with the exact successor",
        tool_calls=(),
        conclusion=None,
        usage={"inputTokens": 12, "outputTokens": 6},
        finish_reason="tool_calls",
        raw_response_digest=canonical_digest({"response": "pc13-transition"}),
        working_set_transition=proposal,
    )


def prepare_working_set(
    continuity: EventSourcedRunContinuity,
) -> tuple[
    HarnessWorkingSetSpec,
    HarnessWorkingSetPin,
    HarnessWorkingSetPin,
    HarnessWorkingViewSource,
    HarnessWorkingViewSource,
    HarnessWorkingViewSource,
]:
    source_a = HarnessWorkingViewSource(
        logical_ref="source://pc13/current",
        logical_generation="generation:a",
        messages=(
            {
                "role": "user",
                "content": "View A. Exact successor source identities are already known.",
            },
        ),
    )
    source_b = HarnessWorkingViewSource(
        logical_ref="source://pc13/current",
        logical_generation="generation:b",
        messages=({"role": "user", "content": "VIEW_B_SELECTED_BY_AGENT"},),
    )
    source_c = HarnessWorkingViewSource(
        logical_ref="source://pc13/current",
        logical_generation="generation:c",
        messages=({"role": "user", "content": "VIEW_C_COMPETING_AGENT"},),
    )
    stored_a = continuity.store_working_view_source(source_a)
    stored_b = continuity.store_working_view_source(source_b)
    stored_c = continuity.store_working_view_source(source_c)
    pin_a = HarnessWorkingSetPin(
        slot="primary",
        logical_ref=source_a.logical_ref,
        logical_generation=source_a.logical_generation,
        resolved_digest=stored_a.digest,
    )
    pin_b = HarnessWorkingSetPin(
        slot="primary",
        logical_ref=source_b.logical_ref,
        logical_generation=source_b.logical_generation,
        resolved_digest=stored_b.digest,
    )
    pin_c = HarnessWorkingSetPin(
        slot="primary",
        logical_ref=source_c.logical_ref,
        logical_generation=source_c.logical_generation,
        resolved_digest=stored_c.digest,
    )
    initial = HarnessWorkingSetSpec.initial(
        "working-attempt:pc13-a",
        pins=(pin_a,),
    )
    continuity.record_working_set(initial)
    committed_a = initial.commit("initial caller-selected view")
    continuity.record_working_set(committed_a)
    return committed_a, pin_b, pin_c, source_a, source_b, source_c

