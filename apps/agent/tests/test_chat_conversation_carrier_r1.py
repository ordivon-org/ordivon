from __future__ import annotations

from ordivon_harness.ordivon.model import AgentToolCall

from ordivon_agent.chat_conversation_carrier_r1 import (
    ChatConversationCarrierBinding,
    ChatConversationCarrierBridge,
    ChatConversationSlot,
)


class FakeChatPort:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.error_tools: set[str] = set()

    def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, dict(arguments)))
        if name in self.error_tools:
            return True, {"error": "ambiguous"}
        if name == "conversation.wake":
            return False, {
                "schemaVersion": 1,
                "kind": "ordivon.conversation-wake",
                "campaignRef": arguments["campaignRef"],
                "agentId": arguments["agentId"],
                "wakeIntentId": arguments["wakeIntentId"],
                "turnRequestId": "019a9af0-7b00-7000-8000-000000000011",
                "placementAction": "CONTINUE",
                "promptSent": True,
            }
        if name == "conversation.turnOutput":
            return False, {
                "schemaVersion": 1,
                "kind": "ordivon.conversation-turn-output-observation",
                "campaignRef": arguments["campaignRef"],
                "agentId": arguments["agentId"],
                "wakeIntentId": arguments["wakeIntentId"],
                "turnRequestId": "019a9af0-7b00-7000-8000-000000000011",
                "observation": {
                    "standing": "CAPTURED",
                    "assistantOutput": "child answer",
                    "assistantOutputDigest": "sha256:" + "7" * 64,
                },
            }
        if name == "conversation.release":
            return False, {
                "schemaVersion": 1,
                "kind": "ordivon.conversation-carrier-release",
                "release": {"standing": "RELEASED"},
            }
        raise AssertionError(name)


def binding() -> ChatConversationCarrierBinding:
    return ChatConversationCarrierBinding(
        parent_harness_run_id="harness-run:chat-parent-r1",
        campaign_ref="sha256:" + "a" * 64,
        slots=(
            ChatConversationSlot(role="producer", agent_id="chat-producer-01"),
            ChatConversationSlot(role="reviewer", agent_id="chat-reviewer-01"),
        ),
    )


def call(suffix: str, name: str, arguments: dict) -> AgentToolCall:
    return AgentToolCall(
        tool_call_id=f"tool-call:{suffix}",
        name=name,
        arguments=arguments,
    )


def test_spawn_maps_native_agent_semantics_to_existing_chat_wake():
    port = FakeChatPort()
    bridge = ChatConversationCarrierBridge(binding(), port)
    observed = bridge.execute(
        call(
            "spawn",
            "agent.spawn",
            {
                "delegationKey": "case-17-producer",
                "role": "producer",
                "objective": "Inspect the exact current Case and return evidence.",
                "contextRefs": ["work:17", "artifact:x"],
            },
        ),
        step_id="step:spawn",
    )

    assert observed.status == "observed"
    child_ref = observed.structured_content["childRef"]
    turn_ref = observed.structured_content["turnRef"]
    assert child_ref.startswith("chat-child:")
    assert turn_ref.startswith("chat-turn:")
    assert observed.structured_content["promptSent"] is True

    name, args = port.calls[0]
    assert name == "conversation.wake"
    assert args["agentId"] == "chat-producer-01"
    assert args["wakeIntentId"] == turn_ref
    assert "Inspect the exact current Case" in args["prompt"]
    assert "work:17" in args["prompt"]
    assert "ORDIVON_AGENT_OUTPUT_BEGIN_" in args["prompt"]
    assert "ORDIVON_AGENT_OUTPUT_END_" in args["prompt"]


def test_followup_reuses_same_chat_child_and_mints_new_exact_turn():
    port = FakeChatPort()
    exact = binding()
    bridge = ChatConversationCarrierBridge(exact, port)
    slot = exact.slot_for_role("reviewer")
    child_ref = exact.child_ref(slot)

    first = bridge.execute(
        call(
            "followup-1",
            "agent.followup",
            {
                "childRef": child_ref,
                "delegationKey": "review-round-1",
                "objective": "Find one falsifier.",
            },
        ),
        step_id="step:followup-1",
    )
    second = bridge.execute(
        call(
            "followup-2",
            "agent.followup",
            {
                "childRef": child_ref,
                "delegationKey": "review-round-2",
                "objective": "Check the repair.",
            },
        ),
        step_id="step:followup-2",
    )

    assert first.structured_content["childRef"] == second.structured_content["childRef"]
    assert first.structured_content["turnRef"] != second.structured_content["turnRef"]
    assert [name for name, _ in port.calls] == ["conversation.wake", "conversation.wake"]


def test_observe_reads_exact_turn_output_not_generic_conversation_tail():
    port = FakeChatPort()
    exact = binding()
    bridge = ChatConversationCarrierBridge(exact, port)
    slot = exact.slot_for_role("producer")
    child_ref = exact.child_ref(slot)
    turn_ref = exact.turn_ref(child_ref, "case-17-producer")

    observed = bridge.execute(
        call(
            "observe",
            "agent.observe",
            {"childRef": child_ref, "turnRef": turn_ref},
        ),
        step_id="step:observe",
    )

    assert observed.status == "observed"
    assert observed.structured_content["standing"] == "CAPTURED"
    assert observed.structured_content["assistantOutput"] == "child answer"
    name, args = port.calls[-1]
    assert name == "conversation.turnOutput"
    assert args == {
        "campaignRef": exact.campaign_ref,
        "agentId": "chat-producer-01",
        "wakeIntentId": turn_ref,
    }


def test_release_maps_to_existing_conversation_release():
    port = FakeChatPort()
    exact = binding()
    bridge = ChatConversationCarrierBridge(exact, port)
    child_ref = exact.child_ref(exact.slot_for_role("reviewer"))

    observed = bridge.execute(
        call("release", "agent.release", {"childRef": child_ref}),
        step_id="step:release",
    )

    assert observed.status == "observed"
    assert port.calls[-1] == (
        "conversation.release",
        {
            "campaignRef": exact.campaign_ref,
            "agentId": "chat-reviewer-01",
        },
    )


def test_provider_mcp_error_fails_closed_without_blind_retry():
    port = FakeChatPort()
    port.error_tools.add("conversation.wake")
    bridge = ChatConversationCarrierBridge(binding(), port)

    observed = bridge.execute(
        call(
            "spawn-error",
            "agent.spawn",
            {
                "delegationKey": "case-error",
                "role": "producer",
                "objective": "Do not duplicate provider effects.",
            },
        ),
        step_id="step:spawn-error",
    )

    assert observed.status == "unknown"
    assert observed.structured_content["retryAuthorized"] is False
