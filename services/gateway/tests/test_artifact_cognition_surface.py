from __future__ import annotations

import asyncio

from mcp import Client

from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.routes import default_routes
from ordivon_gateway.service import GatewayService


class NoopOwnerCaller:
    def is_configured(self, owner_id: str) -> bool:
        return False

    async def call_tool(self, owner_id: str, tool_name: str, arguments: dict):
        raise AssertionError("owner call is not expected while listing tools")


def test_runtime_artifact_surface_is_explicitly_job_evidence_not_artifact_semantics() -> None:
    route = default_routes()["artifact.runtime"]
    assert "Runtime Job Artifact" in route.truth_boundary
    assert "Artifact semantic" in route.truth_boundary

    async def scenario() -> None:
        async with Client(build_server(GatewayService(NoopOwnerCaller()))) as client:
            tools = await client.list_tools()
            artifact = {tool.name: tool for tool in tools.tools}["artifact.read"]
            assert artifact.description is not None
            assert "Runtime Job Artifact" in artifact.description
            assert "Artifact semantic" in artifact.description

    asyncio.run(scenario())
