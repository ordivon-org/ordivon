from __future__ import annotations

import asyncio

import pytest
from jsonschema import Draft202012Validator
from mcp import Client

from ordivon_gateway.contracts import CapabilityInquiryProjection
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService


class LocalStatus:
    def is_configured(self, owner_id):
        return owner_id == "runtime.linux"

    async def call_tool(self, owner_id, name, args):
        assert (owner_id, name, args) == (
            "runtime.linux",
            "runtime.describe",
            {"schemaVersion": 1},
        )
        return {
            "schemaVersion": 1,
            "node": {"nodeId": "fixture"},
            "targets": [{"target": "local_linux", "configured": True, "available": True}],
        }


def test_selection_records_belong_to_the_observed_inquiry():
    async def run():
        async with Client(build_server(GatewayService(LocalStatus())), raise_exceptions=True) as c:
            tool = next(t for t in (await c.list_tools()).tools if t.name == "capability.inquire")
            validator = Draft202012Validator(tool.output_schema)
            for visible, expected in (
                (["execution.resolve"], "unique"),
                ([], "blocked"),
            ):
                result = await c.call_tool(
                    "capability.inquire",
                    {
                        "capability": "execution.linux",
                        "readQuery": {
                            "predicate": "owner.original_operation_resolved",
                            "visibleActions": visible,
                            "effectBudget": ["read"],
                            "availableInputKeys": ["requestId", "capability"],
                        },
                    },
                )
                assert not result.is_error
                actual = result.structured_content
                selection = actual["readSelection"]
                assert selection["standing"] == expected
                CapabilityInquiryProjection.model_validate(actual)
                validator.validate(actual)

                # A selection is a projection of this inquiry, not a separate catalog.
                altered = dict(selection)
                if visible:
                    altered["matches"] = ["artifact.read"]
                else:
                    altered["blocked"] = [selection["blocked"][0] | {"action": "artifact.read"}]
                inconsistent = actual | {"readSelection": altered}
                with pytest.raises(ValueError, match="selection"):
                    CapabilityInquiryProjection.model_validate(inconsistent)
                assert not validator.is_valid(inconsistent)

    asyncio.run(run())
