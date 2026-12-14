"""Compose non-authoritative Host MCP adapters through one Gateway boundary."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from mcp.server import MCPServer
from mcp_types import CallToolResult
from pydantic import TypeAdapter, ValidationError

from ...logic.host_tool_contracts import HostCollectionBytes as HostCollectionBytes
from ...logic.host_tool_contracts import HostMessageBytes as HostMessageBytes
from ...logic.owner_protocol import OwnerCallError
from .attention import register_host_attention_tools
from .read_outputs import MessageReadResponse, WorkListResponse
from .social import register_host_social_tools
from .work import register_host_work_tools

if TYPE_CHECKING:
    from ...service import GatewayService


_READ_OUTPUTS = {
    "message.get": TypeAdapter(MessageReadResponse),
    "work.list": TypeAdapter(WorkListResponse),
}


def register_host_tools(
    server: MCPServer,
    gateway: GatewayService,
    owner_boundary: Callable[[Awaitable[Any]], Awaitable[Any]],
    project_error: Callable[[OwnerCallError], CallToolResult],
) -> None:
    async def _host(tool_name: str, arguments: dict[str, Any]) -> Any:
        result = await owner_boundary(gateway.social_work_call(tool_name, arguments))
        output = _READ_OUTPUTS.get(tool_name)
        if output is None or (isinstance(result, CallToolResult) and result.is_error):
            return result
        # The SDK renders text before output conversion. Reject invalid owner
        # replies before either representation can echo an unexpected field.
        try:
            return output.validate_python(result, strict=True, extra="forbid")
        except ValidationError:
            return project_error(
                OwnerCallError(
                    f"owner tool returned invalid output: host/{tool_name}",
                    owner_id="host",
                    tool_name=tool_name,
                )
            )

    register_host_work_tools(server, _host, project_error)
    register_host_social_tools(server, _host)
    register_host_attention_tools(server, _host)
