from __future__ import annotations

import unittest

import pytest

from anc_canonical import canonical_digest

from ordivon_harness.ordivon.loop import RunStopCode
from ordivon_harness.ordivon.model import AgentRunConclusion, AgentToolCall
import ordivon_harness.domain_tools as domain_tools
from ordivon_harness.domain_tools import (
    AgentToolDefinition,
    DomainToolCatalog,
    DomainToolLoopPlan,
    DomainToolLoopRunner,
    RunBudget,
    HarnessToolObservation,
)
from ordivon_harness.ordivon.model import AgentTurnResult, ScriptedTurnAdapter


class _SecurityPlanBridge:
    catalog = DomainToolCatalog(
        domain_id="domain:security-test",
        revision="team-plans-v1",
        tools=(
            AgentToolDefinition(
                "select_team_plan",
                "Select one admitted side-level plan for this Contest tick.",
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "plan": {
                            "type": "string",
                            "enum": ["native-policy", "sleep"],
                        }
                    },
                    "required": ["plan"],
                },
            ),
            AgentToolDefinition(
                "inspect_hidden_truth",
                "Test-only Tool that must not be granted to the Actor.",
                {"type": "object", "additionalProperties": False},
            ),
        ),
    )
    bridge_identity = {
        "bridgeId": "bridge:security-plan-test",
        "revision": "1",
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def execute(self, call: AgentToolCall, *, step_id: str) -> HarnessToolObservation:
        self.calls.append((step_id, call.name))
        return HarnessToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="observed",
            structured_content={
                "admitted": True,
                "plan": call.arguments["plan"],
            },
        )


def _result(
    suffix: str,
    *,
    calls: tuple[AgentToolCall, ...] = (),
    conclusion: AgentRunConclusion | None = None,
) -> AgentTurnResult:
    return AgentTurnResult(
        model_call_id=f"model-call:domain:{suffix}",
        model_id="ordivon.scripted-model.v1",
        content=None,
        tool_calls=calls,
        conclusion=conclusion,
        usage={"total_tokens": 10},
        finish_reason="tool_calls" if calls else "stop",
        raw_response_digest=canonical_digest({"result": suffix}),
    )


class DomainToolBridgeTests(unittest.TestCase):
    def test_secondary_agent_control_reexports_are_retired(self) -> None:
        for name in (
            "AgentLoopResult",
            "AgentRunConclusion",
            "AgentToolCall",
            "AgentTurnAdapter",
            "CancellationToken",
            "RunStopCode",
        ):
            self.assertFalse(hasattr(domain_tools, name), name)

    def _plan(self, *, allowed_tools: tuple[str, ...] = ("select_team_plan",)):
        return DomainToolLoopPlan(
            harness_run_id="harness-run:security:test",
            assignment_id="assignment:security:test",
            context_digest=canonical_digest({"context": "actor-specific-observation"}),
            initial_messages=(
                {"role": "system", "content": "Choose one granted plan."},
                {"role": "user", "content": "The current observation is bounded."},
            ),
            allowed_tools=allowed_tools,
            budget=RunBudget(4, 2, 100_000, 60_000),
        )

    def test_generic_domain_bridge_runs_through_harness_loop(self) -> None:
        bridge = _SecurityPlanBridge()
        adapter = ScriptedTurnAdapter(
            (
                _result(
                    "tool",
                    calls=(
                        AgentToolCall(
                            "tool-call:security:1",
                            "select_team_plan",
                            {"plan": "sleep"},
                        ),
                    ),
                ),
                _result(
                    "done",
                    conclusion=AgentRunConclusion(
                        "candidate_completed",
                        "Submitted the admitted side-level plan.",
                    ),
                ),
            )
        )
        runner = DomainToolLoopRunner(adapter, bridge)
        plan = self._plan()

        result = runner.run(plan)

        self.assertIs(result.stop_code, RunStopCode.CANDIDATE_COMPLETED)
        self.assertEqual(result.tool_calls, 1)
        self.assertEqual(len(result.observations), 1)
        self.assertEqual(bridge.calls[0][1], "select_team_plan")
        self.assertEqual(
            tuple(tool.name for tool in adapter.requests[0].tools),
            ("select_team_plan",),
        )
        identity = runner.execution_identity(plan)
        self.assertEqual(identity["domain"]["domainId"], "domain:security-test")
        self.assertEqual(
            identity["provider"]["requestedModelId"],
            "ordivon.scripted-model.v1",
        )

    def test_unknown_granted_tool_is_rejected_before_provider_call(self) -> None:
        bridge = _SecurityPlanBridge()
        adapter = ScriptedTurnAdapter(
            (
                _result(
                    "unused",
                    conclusion=AgentRunConclusion(
                        "candidate_completed",
                        "This result must not be consumed.",
                    ),
                ),
            )
        )
        runner = DomainToolLoopRunner(adapter, bridge)

        with self.assertRaisesRegex(ValueError, "unknown Tools"):
            runner.run(self._plan(allowed_tools=("missing_tool",)))
        self.assertEqual(adapter.requests, [])

    def test_catalog_digest_binds_revision_and_tool_shape(self) -> None:
        first = _SecurityPlanBridge.catalog
        second = DomainToolCatalog(
            domain_id=first.domain_id,
            revision="team-plans-v2",
            tools=first.tools,
        )
        self.assertNotEqual(first.digest, second.digest)
        self.assertFalse(hasattr(first, "select"))
        self.assertFalse(hasattr(first, "granted_digest"))


class _ObservationActionBridge:
    catalog = DomainToolCatalog(
        domain_id="domain:maze-gate-test",
        revision="observation-action-v1",
        tools=tuple(
            AgentToolDefinition(name, name, {"type": "object", "additionalProperties": False})
            for name in ("read_workspace", "apply_result", "ungranted_action")
        ),
    )
    bridge_identity = {"bridgeId": "bridge:maze-gate-test"}

    def __init__(self):
        self.calls = []

    def execute(self, call, *, step_id):
        self.calls.append(call.name)
        return HarnessToolObservation(
            call.tool_call_id, call.name, "observed", {"value": "fixed"}
        )


@pytest.mark.parametrize(
    "second,tool_budget,no_progress_limit,expected_calls,expected_surface",
    [
        ("apply_result", 2, 3, ["read_workspace", "apply_result"], ("apply_result",)),
        ("read_workspace", 2, 3, ["read_workspace"], ("apply_result",)),
        ("ungranted_action", 2, 3, ["read_workspace"], ("apply_result",)),
        ("apply_result", 1, 3, ["read_workspace"], ()),
    ],
)
def test_observation_only_gate_retains_granted_action_not_more_reads(
    second, tool_budget, no_progress_limit, expected_calls, expected_surface
):
    bridge = _ObservationActionBridge()
    adapter = ScriptedTurnAdapter((
        _result("maze-read", calls=(AgentToolCall("tool-call:maze-read", "read_workspace", {}),)),
        _result("maze-action", calls=(AgentToolCall("tool-call:maze-action", second, {}),)),
        _result("maze-done", conclusion=AgentRunConclusion("candidate_completed", "Fixture result")),
    ))
    plan = DomainToolLoopPlan(
        harness_run_id="harness-run:maze-gate",
        assignment_id="assignment:maze-gate",
        context_digest=canonical_digest({"task": "observe then act"}),
        initial_messages=({"role": "user", "content": "Observe then apply."},),
        allowed_tools=("read_workspace", "apply_result"),
        budget=RunBudget(3, tool_budget, 32768, 30000,
                         max_observation_only_turns=1,
                         max_no_progress_turns=no_progress_limit),
    )
    result = DomainToolLoopRunner(adapter, bridge).run(plan)
    assert bridge.calls == expected_calls
    assert tuple(t.name for t in adapter.requests[1].tools) == expected_surface
    if second == "apply_result" and tool_budget == 2:
        assert result.stop_code is RunStopCode.CANDIDATE_COMPLETED
    else:
        assert result.stop_code is RunStopCode.NO_PROGRESS


@pytest.mark.parametrize("no_progress_limit,expected_calls,expected_third_surface", [
    (1, ["read_workspace", "read_workspace"], ()),
    (3, ["read_workspace", "read_workspace", "apply_result"], ("apply_result",)),
])
def test_no_progress_gate_remains_stronger_than_observation_only_limit(
    no_progress_limit, expected_calls, expected_third_surface
):
    bridge = _ObservationActionBridge()
    adapter = ScriptedTurnAdapter(tuple(
        _result(f"maze-strong-{i}", calls=(AgentToolCall(
            f"tool-call:maze-strong-{i}", name, {},
        ),))
        for i, name in enumerate(("read_workspace", "read_workspace", "apply_result"))
    ) + (_result("maze-strong-done", conclusion=AgentRunConclusion(
        "candidate_completed", "Fixture result",
    )),))
    plan = DomainToolLoopPlan(
        harness_run_id="harness-run:maze-strong",
        assignment_id="assignment:maze-strong",
        context_digest=canonical_digest({"task": "repeated observation"}),
        initial_messages=({"role": "user", "content": "Observe then apply."},),
        allowed_tools=("read_workspace", "apply_result"),
        budget=RunBudget(4, 4, 32768, 30000,
                         max_observation_only_turns=2,
                         max_no_progress_turns=no_progress_limit),
    )
    result = DomainToolLoopRunner(adapter, bridge).run(plan)
    assert bridge.calls == expected_calls
    assert tuple(t.name for t in adapter.requests[2].tools) == expected_third_surface
    if no_progress_limit == 1:
        assert result.stop_code is RunStopCode.NO_PROGRESS
    else:
        assert result.stop_code is RunStopCode.CANDIDATE_COMPLETED
        assert tuple(t.name for t in adapter.requests[3].tools) == (
            "read_workspace", "apply_result",
        )



if __name__ == "__main__":
    unittest.main()
