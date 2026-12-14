"""Retire advisory aliases without creating execution or scientific authority."""

from __future__ import annotations

import asyncio

import pytest
from mcp import Client

from ordivon_gateway.logic.execution_refs import GatewayError
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService

RETIRED = (
    "research.citation.metadata",
    "research.data.exploration",
    "research.experimental.design",
    "research.literature.discovery",
    "research.peer.review",
    "research.publication.closure",
    "research.publication.perceptual-conformance",
    "research.scholarly.intelligence",
    "research.scientific.writing",
    "research.statistical.analysis",
    "research.study.birth",
    "research.study.verify",
    "research.visualization",
)


class Owner:
    def __init__(self):
        self.calls = []

    def is_configured(self, owner_id):
        return owner_id == "skills"

    async def call_tool(self, owner_id, name, arguments):
        self.calls.append((owner_id, name, arguments))
        assert (owner_id, name) == ("skills", "skills.resolve")
        return {
            "snapshotRevision": "sha256:owner",
            "resolved": {
                "skillId": "codex-user/paper-lookup",
                "instructionAuthority": "ADVISORY",
                "instructionDigest": "sha256:instruction",
                "packageRevision": "sha256:package",
            },
        }


@pytest.mark.parametrize("capability", RETIRED)
def test_retired_alias_never_routes_or_executes(capability):
    owner = Owner()
    service = GatewayService(owner)

    async def verify():
        with pytest.raises(GatewayError, match="unknown capability"):
            await service.capability_describe(capability)
        with pytest.raises(GatewayError, match="unknown capability"):
            await service.capability_inquire(capability=capability)
        with pytest.raises(GatewayError):
            await service.execution_submit(
                capability=capability,
                request_id="retired-alias-check",
                workspace_id="fixture",
                executable="/usr/bin/true",
                args=[],
            )
        assert owner.calls == []

    asyncio.run(verify())


def test_native_skill_consumer_uses_exact_owner_arguments_without_research_alias():
    owner = Owner()
    service = GatewayService(owner)
    args = {"ref": "paper-lookup", "workspaceId": "ordivon-next", "invocationMode": "explicit"}

    async def verify():
        async with Client(build_server(service), raise_exceptions=True) as client:
            tools = {item.name for item in (await client.list_tools()).tools}
            assert "capability.resolve" not in tools
            assert "skills.call" in tools
            search = await client.call_tool("capability.search", {"query": "research"})
            assert search.structured_content["total_matches"] == 0
            assert owner.calls == []
            result = await client.call_tool(
                "skills.call", {"operation": "resolve", "arguments": args}
            )
            assert not result.is_error
            resolved = result.structured_content["resolved"]
            assert resolved["instructionAuthority"] == "ADVISORY"
            assert resolved["skillId"] == "codex-user/paper-lookup"
            assert owner.calls == [("skills", "skills.resolve", args)]

    asyncio.run(verify())
