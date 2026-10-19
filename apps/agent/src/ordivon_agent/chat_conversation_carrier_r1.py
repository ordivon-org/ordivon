"""ChatGPT Chat conversation pool as a bounded Ordivon Agent carrier.

This module is glue only. Agent Automation owns ChatGPT conversation identity,
Temporal/effect fencing, Browser carrier lifecycle, and provider observations.
The bridge exposes the already-existing lifecycle as native-like Agent Tools.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from anc_canonical import JsonValue, canonical_digest
from ordivon_harness.agent_tool_observation import HarnessToolObservation
from ordivon_harness.domain_tools import DomainToolCatalog
from ordivon_harness.mcp_http_client import LoopbackMcpEndpoint, OfficialMcpClient
from ordivon_harness.ordivon.model import AgentToolCall, AgentToolDefinition
from ordivon_harness.ordivon.tool_errors import ToolBridgeError, ToolBridgeErrorKind

_SLOT_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class ChatConversationMcpPort(Protocol):
    def call_tool(
        self, name: str, arguments: dict[str, JsonValue]
    ) -> tuple[bool, dict[str, JsonValue]]: ...


def _text(value: object, label: str, *, max_bytes: int) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value.encode("utf-8")) > max_bytes
    ):
        raise ValueError(f"{label} must be non-empty, trimmed, and <= {max_bytes} UTF-8 bytes")
    return value


def _turn_markers(turn_ref: str) -> tuple[str, str]:
    suffix = hashlib.sha256(turn_ref.encode("utf-8")).hexdigest()[:24]
    return (
        f"ORDIVON_AGENT_OUTPUT_BEGIN_{suffix}",
        f"ORDIVON_AGENT_OUTPUT_END_{suffix}",
    )


@dataclass(frozen=True, slots=True)
class ChatConversationSlot:
    role: str
    agent_id: str

    def __post_init__(self) -> None:
        _text(self.role, "Chat slot role", max_bytes=200)
        _text(self.agent_id, "Chat slot agentId", max_bytes=128)
        if _SLOT_RE.fullmatch(self.agent_id) is None:
            raise ValueError("Chat slot agentId must match [A-Za-z0-9._-]{1,128}")


@dataclass(frozen=True, slots=True)
class ChatConversationCarrierBinding:
    parent_harness_run_id: str
    campaign_ref: str
    slots: tuple[ChatConversationSlot, ...]

    def __post_init__(self) -> None:
        parent = _text(self.parent_harness_run_id, "Parent Harness Run", max_bytes=300)
        if not parent.startswith("harness-run:"):
            raise ValueError("Parent Harness Run must start with harness-run:")
        campaign = _text(self.campaign_ref, "Chat campaignRef", max_bytes=71)
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", campaign):
            raise ValueError("Chat campaignRef must be sha256:<64 lowercase hex>")
        slots = tuple(sorted(self.slots, key=lambda item: (item.role, item.agent_id)))
        if not slots:
            raise ValueError("Chat carrier requires at least one admitted slot")
        roles = [item.role for item in slots]
        agent_ids = [item.agent_id for item in slots]
        if len(roles) != len(set(roles)):
            raise ValueError("Chat carrier roles must be unique; use explicit worker-N roles")
        if len(agent_ids) != len(set(agent_ids)):
            raise ValueError("Chat carrier agentIds must be unique")
        object.__setattr__(self, "slots", slots)

    @property
    def digest(self) -> str:
        return canonical_digest(
            {
                "schemaVersion": 1,
                "kind": "ordivon.chat-conversation-carrier-binding",
                "parentHarnessRunId": self.parent_harness_run_id,
                "campaignRef": self.campaign_ref,
                "slots": [{"role": item.role, "agentId": item.agent_id} for item in self.slots],
            }
        )

    @property
    def parent_key(self) -> str:
        return self.digest[7:19]

    def slot_for_role(self, role: str) -> ChatConversationSlot:
        for slot in self.slots:
            if slot.role == role:
                return slot
        raise ToolBridgeError(
            f"Chat child role is outside the carrier grant: {role}",
            kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
        )

    def slot_for_child(self, child_ref: str) -> ChatConversationSlot:
        parts = child_ref.split(":")
        if len(parts) != 4 or parts[:2] != ["chat-child", self.parent_key]:
            raise ToolBridgeError(
                "Chat childRef is outside this parent binding",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )
        agent_id = parts[2]
        expected_suffix = hashlib.sha256(f"{self.digest}|{agent_id}".encode()).hexdigest()[:24]
        if parts[3] != expected_suffix:
            raise ToolBridgeError(
                "Chat childRef identity digest differs",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )
        for slot in self.slots:
            if slot.agent_id == agent_id:
                return slot
        raise ToolBridgeError(
            "Chat childRef agentId is outside this carrier grant",
            kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
        )

    def child_ref(self, slot: ChatConversationSlot) -> str:
        suffix = hashlib.sha256(f"{self.digest}|{slot.agent_id}".encode()).hexdigest()[:24]
        return f"chat-child:{self.parent_key}:{slot.agent_id}:{suffix}"

    def turn_ref(self, child_ref: str, delegation_key: str) -> str:
        self.slot_for_child(child_ref)
        key = _text(delegation_key, "Chat delegation key", max_bytes=200)
        suffix = hashlib.sha256(f"{self.digest}|{child_ref}|{key}".encode()).hexdigest()[:32]
        slot = self.slot_for_child(child_ref)
        return f"chat-turn:{self.parent_key}:{slot.agent_id}:{suffix}"

    def slot_for_turn(self, turn_ref: str) -> ChatConversationSlot:
        parts = turn_ref.split(":")
        if len(parts) != 4 or parts[:2] != ["chat-turn", self.parent_key]:
            raise ToolBridgeError(
                "Chat turnRef is outside this parent binding",
                kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
            )
        for slot in self.slots:
            if slot.agent_id == parts[2]:
                return slot
        raise ToolBridgeError(
            "Chat turnRef agentId is outside this carrier grant",
            kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
        )


_AGENT_SPAWN = AgentToolDefinition(
    name="agent.spawn",
    description=(
        "Assign one bounded objective to an admitted ChatGPT Chat pool slot. "
        "The bridge authors the exact continuation prompt and stable wake identity."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["delegationKey", "role", "objective"],
        "properties": {
            "delegationKey": {"type": "string", "minLength": 1, "maxLength": 200},
            "role": {"type": "string", "minLength": 1, "maxLength": 200},
            "objective": {"type": "string", "minLength": 1, "maxLength": 24576},
            "contextRefs": {
                "type": "array",
                "maxItems": 32,
                "items": {"type": "string", "minLength": 1, "maxLength": 500},
            },
        },
    },
)

_AGENT_OBSERVE = AgentToolDefinition(
    name="agent.observe",
    description="Read the exact Chat response for one previously admitted turnRef.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["childRef", "turnRef"],
        "properties": {
            "childRef": {"type": "string", "minLength": 1, "maxLength": 256},
            "turnRef": {"type": "string", "minLength": 1, "maxLength": 512},
        },
    },
)

_AGENT_FOLLOWUP = AgentToolDefinition(
    name="agent.followup",
    description="Send one bounded follow-up to the same Chat child conversation.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["childRef", "delegationKey", "objective"],
        "properties": {
            "childRef": {"type": "string", "minLength": 1, "maxLength": 256},
            "delegationKey": {"type": "string", "minLength": 1, "maxLength": 200},
            "objective": {"type": "string", "minLength": 1, "maxLength": 24576},
        },
    },
)

_AGENT_RELEASE = AgentToolDefinition(
    name="agent.release",
    description=(
        "Release the exact user-browser carrier for one Chat child after output completion. "
        "This does not delete the provider conversation."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["childRef"],
        "properties": {"childRef": {"type": "string", "minLength": 1, "maxLength": 256}},
    },
)

CHAT_CONVERSATION_AGENT_CATALOG = DomainToolCatalog(
    domain_id="domain:chat-conversation-agent-carrier",
    revision="chat-conversation-carrier-r1",
    tools=(_AGENT_SPAWN, _AGENT_OBSERVE, _AGENT_FOLLOWUP, _AGENT_RELEASE),
)


class ChatConversationCarrierBridge:
    catalog = CHAT_CONVERSATION_AGENT_CATALOG

    def __init__(
        self,
        binding: ChatConversationCarrierBinding,
        client: ChatConversationMcpPort,
    ) -> None:
        self.binding = binding
        self.client = client
        self.catalog_digest = self.catalog.digest
        self.grant_digest = self.catalog._granted_digest(
            tuple(tool.name for tool in self.catalog.tools)
        )
        self.bridge_identity: dict[str, JsonValue] = {
            "schemaVersion": 1,
            "kind": "ordivon.chat-conversation-agent-carrier",
            "bindingDigest": binding.digest,
            "campaignRef": binding.campaign_ref,
        }

    def definitions(self) -> tuple[AgentToolDefinition, ...]:
        return self.catalog.tools

    @staticmethod
    def _args(
        call: AgentToolCall,
        *,
        allowed: set[str],
        required: set[str],
    ) -> dict[str, Any]:
        if call.argument_error is not None:
            raise ToolBridgeError(
                f"Chat Agent arguments are invalid: {call.argument_error}",
                kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
            )
        if not isinstance(call.arguments, dict):
            raise ToolBridgeError(
                "Chat Agent arguments must be an object",
                kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
            )
        unknown = set(call.arguments) - allowed
        missing = required - set(call.arguments)
        if unknown or missing:
            raise ToolBridgeError(
                f"Chat Agent argument fields differ; unknown={sorted(unknown)} missing={sorted(missing)}",
                kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
            )
        return dict(call.arguments)

    def _call(
        self, call: AgentToolCall, tool: str, arguments: dict[str, JsonValue]
    ) -> dict[str, JsonValue]:
        is_error, payload = self.client.call_tool(tool, arguments)
        if is_error:
            return {
                "schemaVersion": 1,
                "kind": "ordivon.chat-agent-unknown",
                "mcpTool": tool,
                "retryAuthorized": False,
                "providerPayload": payload,
            }
        return payload

    def _prompt(
        self,
        *,
        child_ref: str,
        turn_ref: str,
        role: str,
        objective: str,
        context_refs: tuple[str, ...] = (),
    ) -> str:
        begin, end = _turn_markers(turn_ref)
        refs = "\n".join(f"- {item}" for item in context_refs) or "- none"
        return (
            f"ORDIVON_CHILD_REF={child_ref}\n"
            f"ORDIVON_TURN_REF={turn_ref}\n"
            f"ROLE={role}\n\n"
            f"OBJECTIVE\n{objective}\n\n"
            f"CONTEXT_REFERENCES (navigation only; they do not grant authority)\n{refs}\n\n"
            "Complete the bounded objective using only authority already available in this Chat. "
            "Do not claim effects you did not verify. Return the complete answer between these "
            "exact marker lines so the existing Ordivon observer can bind this exact turn:\n"
            f"{begin}\n"
            "<answer>\n"
            f"{end}"
        )

    def _wake(
        self,
        call: AgentToolCall,
        *,
        slot: ChatConversationSlot,
        child_ref: str,
        delegation_key: str,
        objective: str,
        context_refs: tuple[str, ...] = (),
    ) -> HarnessToolObservation:
        turn_ref = self.binding.turn_ref(child_ref, delegation_key)
        prompt = self._prompt(
            child_ref=child_ref,
            turn_ref=turn_ref,
            role=slot.role,
            objective=objective,
            context_refs=context_refs,
        )
        payload = self._call(
            call,
            "conversation.wake",
            {
                "campaignRef": self.binding.campaign_ref,
                "agentId": slot.agent_id,
                "wakeIntentId": turn_ref,
                "prompt": prompt,
            },
        )
        if payload.get("kind") == "ordivon.chat-agent-unknown":
            return HarnessToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="unknown",
                structured_content={
                    **payload,
                    "childRef": child_ref,
                    "turnRef": turn_ref,
                },
                reconciled=True,
            )
        prompt_sent = payload.get("promptSent")
        delivery_standing = (
            "SENT" if prompt_sent is True else "PREPARING" if prompt_sent is False else "UNKNOWN"
        )
        return HarnessToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="observed",
            structured_content={
                "schemaVersion": 1,
                "kind": "ordivon.chat-agent-turn-admission",
                "childRef": child_ref,
                "turnRef": turn_ref,
                "campaignRef": self.binding.campaign_ref,
                "agentId": slot.agent_id,
                "placementAction": payload.get("placementAction"),
                "promptSent": prompt_sent,
                "deliveryStanding": delivery_standing,
                "turnRequestId": payload.get("turnRequestId"),
                "providerAdmission": payload,
            },
        )

    def execute(self, call: AgentToolCall, *, step_id: str) -> HarnessToolObservation:
        _ = step_id
        if call.name == "agent.spawn":
            args = self._args(
                call,
                allowed={"delegationKey", "role", "objective", "contextRefs"},
                required={"delegationKey", "role", "objective"},
            )
            role = _text(args["role"], "Chat child role", max_bytes=200)
            objective = _text(args["objective"], "Chat child objective", max_bytes=24576)
            delegation_key = _text(args["delegationKey"], "Chat delegation key", max_bytes=200)
            refs_raw = args.get("contextRefs", [])
            if not isinstance(refs_raw, list) or any(not isinstance(v, str) for v in refs_raw):
                raise ToolBridgeError(
                    "Chat contextRefs must be a string array",
                    kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
                )
            refs = tuple(_text(v, "Chat contextRef", max_bytes=500) for v in refs_raw)
            slot = self.binding.slot_for_role(role)
            child_ref = self.binding.child_ref(slot)
            return self._wake(
                call,
                slot=slot,
                child_ref=child_ref,
                delegation_key=delegation_key,
                objective=objective,
                context_refs=refs,
            )

        if call.name == "agent.followup":
            args = self._args(
                call,
                allowed={"childRef", "delegationKey", "objective"},
                required={"childRef", "delegationKey", "objective"},
            )
            child_ref = _text(args["childRef"], "Chat childRef", max_bytes=256)
            slot = self.binding.slot_for_child(child_ref)
            return self._wake(
                call,
                slot=slot,
                child_ref=child_ref,
                delegation_key=_text(args["delegationKey"], "Chat delegation key", max_bytes=200),
                objective=_text(args["objective"], "Chat follow-up objective", max_bytes=24576),
            )

        if call.name == "agent.observe":
            args = self._args(
                call,
                allowed={"childRef", "turnRef"},
                required={"childRef", "turnRef"},
            )
            child_ref = _text(args["childRef"], "Chat childRef", max_bytes=256)
            turn_ref = _text(args["turnRef"], "Chat turnRef", max_bytes=512)
            child_slot = self.binding.slot_for_child(child_ref)
            turn_slot = self.binding.slot_for_turn(turn_ref)
            if child_slot.agent_id != turn_slot.agent_id:
                raise ToolBridgeError(
                    "Chat turnRef belongs to a different child",
                    kind=ToolBridgeErrorKind.AUTHORITY_DENIED,
                )
            payload = self._call(
                call,
                "conversation.turnOutput",
                {
                    "campaignRef": self.binding.campaign_ref,
                    "agentId": child_slot.agent_id,
                    "wakeIntentId": turn_ref,
                },
            )
            if payload.get("kind") == "ordivon.chat-agent-unknown":
                return HarnessToolObservation(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    status="unknown",
                    structured_content={
                        **payload,
                        "childRef": child_ref,
                        "turnRef": turn_ref,
                    },
                    reconciled=True,
                )
            observation = payload.get("observation")
            standing = observation.get("standing") if isinstance(observation, dict) else None
            return HarnessToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="observed",
                structured_content={
                    "schemaVersion": 1,
                    "kind": "ordivon.chat-agent-turn-observation",
                    "childRef": child_ref,
                    "turnRef": turn_ref,
                    "campaignRef": self.binding.campaign_ref,
                    "agentId": child_slot.agent_id,
                    "standing": standing,
                    "assistantOutput": (
                        observation.get("assistantOutput")
                        if isinstance(observation, dict)
                        else None
                    ),
                    "assistantOutputDigest": (
                        observation.get("assistantOutputDigest")
                        if isinstance(observation, dict)
                        else None
                    ),
                    "providerObservation": payload,
                },
            )

        if call.name == "agent.release":
            args = self._args(
                call,
                allowed={"childRef"},
                required={"childRef"},
            )
            child_ref = _text(args["childRef"], "Chat childRef", max_bytes=256)
            slot = self.binding.slot_for_child(child_ref)
            payload = self._call(
                call,
                "conversation.release",
                {
                    "campaignRef": self.binding.campaign_ref,
                    "agentId": slot.agent_id,
                },
            )
            status = (
                "unknown" if payload.get("kind") == "ordivon.chat-agent-unknown" else "observed"
            )
            return HarnessToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status=status,
                structured_content={
                    "schemaVersion": 1,
                    "kind": "ordivon.chat-agent-release",
                    "childRef": child_ref,
                    "campaignRef": self.binding.campaign_ref,
                    "agentId": slot.agent_id,
                    "providerRelease": payload,
                    "retryAuthorized": False if status == "unknown" else None,
                },
                reconciled=status == "unknown",
            )

        raise ToolBridgeError(
            f"Chat Agent carrier does not expose {call.name}",
            kind=ToolBridgeErrorKind.MODEL_CORRECTABLE,
        )


def create_live_chat_conversation_bridge(
    binding: ChatConversationCarrierBinding,
    *,
    endpoint_url: str = "http://127.0.0.1:8896/mcp",
    bearer_token_file: Path = Path("/etc/ordivon/agent-automation-mcp.token"),
    timeout_seconds: float = 30.0,
) -> ChatConversationCarrierBridge:
    """Compose the existing Agent Automation MCP into the Chat carrier."""
    client = OfficialMcpClient(
        LoopbackMcpEndpoint(endpoint_url),
        bearer_token_file=Path(bearer_token_file),
        timeout_seconds=timeout_seconds,
    )
    return ChatConversationCarrierBridge(binding, client)


__all__ = [
    "CHAT_CONVERSATION_AGENT_CATALOG",
    "ChatConversationCarrierBinding",
    "ChatConversationCarrierBridge",
    "ChatConversationMcpPort",
    "ChatConversationSlot",
    "create_live_chat_conversation_bridge",
]
