"""Shared synthetic ToolProgram contract and provider-loop fixtures."""

from __future__ import annotations

from anc_canonical import canonical_digest
from ordivon_harness.agent_tool_observation import HarnessToolObservation
from ordivon_harness.ordivon.loop import RunBudget
from ordivon_harness.ordivon.model import (
    AgentRunConclusion,
    AgentToolCall,
    AgentToolDefinition,
    AgentTurnResult,
    ScriptedTurnAdapter,
)
from ordivon_harness.tool_program import (
    HarnessToolProgram,
    HarnessToolProgramAction,
    HarnessToolProgramStep,
    observation_ref,
)


READ = AgentToolDefinition(
    "read_value",
    "Read one value.",
    {
        "type": "object",
        "additionalProperties": False,
        "properties": {"key": {"type": "string"}},
        "required": ["key"],
    },
)


LOOKUP = AgentToolDefinition(
    "lookup_value",
    "Lookup a value by an exact query.",
    {
        "type": "object",
        "additionalProperties": False,
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
)


WRITE = AgentToolDefinition(
    "write_value",
    "Mutate one value.",
    {
        "type": "object",
        "additionalProperties": False,
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
    },
)


class Bridge:
    catalog_digest = canonical_digest({"tools": ["read_value", "lookup_value", "write_value"]})

    def __init__(self, *, stop_on: str | None = None, stop_status: str = "unknown") -> None:
        self.calls: list[tuple[AgentToolCall, str]] = []
        self.stop_on = stop_on
        self.stop_status = stop_status

    def definitions(self):
        return (READ, LOOKUP, WRITE)

    def execute(self, call: AgentToolCall, *, step_id: str) -> HarnessToolObservation:
        self.calls.append((call, step_id))
        if call.name == self.stop_on:
            return HarnessToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status=self.stop_status,
                structured_content={"terminal": self.stop_status},
            )
        if call.name == "read_value":
            content = {"value": "needle", "digest": "sha256:" + "a" * 64}
        elif call.name == "lookup_value":
            content = {"query": call.arguments["query"], "matches": ["m1", "m2"]}
        elif call.name == "write_value":
            content = {"written": call.arguments["value"]}
        else:
            raise AssertionError(call.name)
        return HarnessToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="observed",
            structured_content=content,
        )


def dependent_program() -> HarnessToolProgram:
    return HarnessToolProgram(
        steps=(
            HarnessToolProgramStep("read", "read_value", {"key": "source"}),
            HarnessToolProgramStep(
                "lookup",
                "lookup_value",
                {"query": observation_ref("read", "value")},
            ),
        ),
        outputs={
            "query": observation_ref("lookup", "query"),
            "matches": observation_ref("lookup", "matches"),
            "sourceDigest": observation_ref("read", "digest"),
        },
    )


def program_turn(suffix: str) -> AgentTurnResult:
    action = HarnessToolProgramAction(
        action_call_id=f"program-action:p2-integration:{suffix}",
        program=dependent_program(),
    )
    return AgentTurnResult(
        model_call_id=f"model-call:p2-integration:{suffix}:program",
        model_id=ScriptedTurnAdapter.model_id,
        content="Plan one bounded ToolProgram.",
        tool_calls=(),
        conclusion=None,
        usage={"inputTokens": 10, "outputTokens": 5},
        finish_reason="tool_calls",
        raw_response_digest=canonical_digest({"suffix": suffix, "programAction": action.to_dict()}),
        tool_program_action=action,
    )


def complete_turn(suffix: str) -> AgentTurnResult:
    return AgentTurnResult(
        model_call_id=f"model-call:p2-integration:{suffix}:complete",
        model_id=ScriptedTurnAdapter.model_id,
        content="complete",
        tool_calls=(),
        conclusion=AgentRunConclusion(
            status="candidate_completed",
            summary="The bounded dependent observations completed.",
        ),
        usage={"inputTokens": 10, "outputTokens": 5},
        finish_reason="stop",
        raw_response_digest=canonical_digest({"suffix": suffix, "complete": True}),
    )


def budget() -> RunBudget:
    return RunBudget(
        max_model_calls=4,
        max_tool_calls=4,
        max_observation_bytes=262_144,
        max_wall_time_ms=60_000,
        max_total_tokens=100_000,
        max_model_retries=1,
        max_tool_corrections=1,
        max_conclusion_corrections=1,
        max_observation_only_turns=4,
        max_no_progress_turns=3,
    )
