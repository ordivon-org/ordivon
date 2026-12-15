"""Host continuity transport adapter, independent of the MCP registration layer.

Host is the only authority for Work, Topic and Message state. This adapter
does not create Actor identity, authorize tools or synthesize Host success.
"""

from __future__ import annotations

from typing import Any

from ...logic.execution_refs import GatewayError
from ...logic.host_reference_discovery import request_references
from ...logic.host_tool_contracts import (
    HOST_READ_SELECTORS,
    HOST_READ_TOOLS,
    SOCIAL_WORK_HOST_TOOLS,
    current_public_tool_call,
    host_read_transport_route,
)
from ...logic.owner_protocol import OwnerCallError, OwnerToolCaller


class HostContinuityAdapter:
    def __init__(self, caller: OwnerToolCaller) -> None:
        self._caller = caller

    async def call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool_name not in SOCIAL_WORK_HOST_TOOLS:
            raise GatewayError(f"unsupported Host Social Work tool: {tool_name}")
        # The existing Security middleware binds the actual public MCP action
        # around call_next. Refuse a different delegated effect or resource
        # before contacting the natural Host. This is *not* a second PDP:
        # Principal/issuer/ALLOW belong solely to the existing PEP.
        public_request = current_public_tool_call()
        if public_request is not None:
            public_action, public_arguments = public_request
            if public_action != tool_name:
                raise GatewayError("Gateway public action does not match delegated Owner tool")
            for selector in HOST_READ_SELECTORS.get(tool_name, ()):
                if (
                    selector in public_arguments
                    and arguments.get(selector) != public_arguments[selector]
                ):
                    raise GatewayError(
                        "Gateway authorized Host selector changed before Owner dispatch"
                    )
            for key, value in public_arguments.items():
                if key not in arguments or arguments[key] != value:
                    raise GatewayError(
                        "Gateway public Host arguments changed before Owner dispatch"
                    )
        # A declared protected read URL is sticky: if its credentials or
        # connection fail, DO NOT retry against the legacy writable Host.
        owner_route = (
            host_read_transport_route(self._caller) if tool_name in HOST_READ_TOOLS else "host"
        )
        references = request_references(arguments)
        recovery_request = None
        if tool_name == "topic.resume":
            topic = arguments.get("topicRef")
            cursor = arguments.get("afterSequence")
            max_bytes = arguments.get("maxBytes")
            if isinstance(cursor, dict):
                cursor = cursor.get("afterSequence") if cursor.get("topicRef") == topic else None
            if isinstance(topic, str) and type(cursor) is int and type(max_bytes) is int:
                recovery_request = (topic, cursor, max_bytes)
        try:
            result = await self._caller.call_tool(owner_route, tool_name, arguments)
        except OwnerCallError as exc:
            matches = (exc.owner_id, exc.tool_name) == (owner_route, tool_name)
            exc.host_references = references if matches else frozenset()
            exc.topic_resume_request = recovery_request if matches else None
            raise
        if not isinstance(result, dict):
            raise GatewayError("Host Social Work owner returned non-object response")
        return result
