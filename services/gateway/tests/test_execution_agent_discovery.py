from __future__ import annotations

import asyncio

from mcp import Client

from ordivon_gateway.mcp_server import build_server


def test_agent_execution_discovery_exposes_provider_context_and_resume_coordinates() -> None:
    """An Agent must discover the existing rules before making a failing RPC."""

    async def run() -> None:
        async with Client(build_server(), raise_exceptions=True) as client:
            by_name = {tool.name: tool for tool in (await client.list_tools()).tools}
            submit = by_name["execution.submit"].description or ""
            assert "execution.linux" in submit and "string" in submit
            assert "execution.harness" in submit
            assert "execution.windows" in submit and "object" in submit
            assert "requestId" in submit and "capability.describe" in submit
            for name in ("execution.inspect", "execution.get"):
                wire = by_name[name].model_dump(by_alias=True, exclude_none=True)
                operation = wire["_meta"]["org.ordivon/operation"]
                assert operation["version"] == 1 and operation["backend"] == "gateway"
                required = operation["verifiedHttpRequires"]
                assert set(required) == {"operationRef", "requestId", "capability"}
                assert set(required) <= wire["inputSchema"]["properties"].keys()
                assert wire["annotations"]["readOnlyHint"] is (name == "execution.inspect")
                if name == "execution.inspect":
                    assert operation["effects"] == ["read"]
                else:
                    assert {"read", "reconcile", "mayDispatch"} <= set(operation["effects"])
            for name in ("execution.cancel", "artifact.read"):
                text = by_name[name].description or ""
                assert "HTTP" in text and "original requestId" in text
                assert "capability" in text and "operationRef" in text
            resolve = by_name["execution.resolve"].description or ""
            assert "original requestId" in resolve and "capability" in resolve
            assert "before retry" in resolve

    asyncio.run(run())


def test_http_reattachment_survives_metadata_and_prose_erasure():
    from itertools import combinations

    import pytest

    from ordivon_gateway.contracts import ReadinessCheck
    from ordivon_gateway.service import GatewayService

    class Status:
        def is_configured(self, owner_id):
            return owner_id == "runtime.linux"

        async def call_tool(self, owner_id, tool, args):
            assert (owner_id, tool, args) == (
                "runtime.linux",
                "runtime.describe",
                {"schemaVersion": 1},
            )
            return {
                "schemaVersion": 1,
                "node": {"nodeId": "native-linux"},
                "targets": [{"target": "local_linux", "configured": True, "available": True}],
            }

    async def run():
        async with Client(build_server(GatewayService(Status())), raise_exceptions=True) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            rows = {}
            for cap in ("execution.linux", "artifact.runtime"):
                result = await client.call_tool("capability.inquire", {"capability": cap})
                for row in result.structured_content["inquiry"]["next_checks"]:
                    row.pop("expected_evidence", None)
                    if row.get("operation") is not None:
                        rows[row["action"]] = row
            identity = {"capability", "requestId"}
            original = identity | {"operationRef"}
            required = {
                "execution.resolve": identity,
                "execution.inspect": original,
                "execution.get": original,
                "artifact.read": original | {"artifactId"},
            }
            assert rows.keys() == required.keys()
            for name, row in rows.items():
                t = tools[name]
                op = row["operation"]
                assert op == t.meta["org.ordivon/operation"]
                assert set(op["verifiedHttpRequires"]) == required[name]
                assert (
                    set(t.input_schema["required"])
                    <= required[name]
                    <= t.input_schema["properties"].keys()
                )
                assert row["probe"] is None
                assert ReadinessCheck.model_validate(row).action == name
                for patch in ({"verifiedHttpRequires": []}, {"effects": []}, {"backend": "owner"}):
                    with pytest.raises(ValueError):
                        ReadinessCheck.model_validate(row | {"operation": op | patch})
            with pytest.raises(ValueError):
                ReadinessCheck.model_validate(
                    rows["execution.get"] | {"operation": rows["execution.inspect"]["operation"]}
                )
            for k in range(5):
                for keys in combinations(sorted(required["artifact.read"]), k):
                    known = set(keys)
                    candidates = {
                        name
                        for name, row in rows.items()
                        if row["operation"]["effects"] == ["read"]
                        and set(row["operation"]["verifiedHttpRequires"]) <= known
                    }
                    assert candidates == {
                        name
                        for name, inputs in required.items()
                        if name != "execution.get" and inputs <= known
                    }

            query = {
                "visibleActions": ["execution.resolve", "execution.get", "artifact.read"],
                "availableInputKeys": ["requestId", "capability"],
                "effectBudget": ["read"],
            }

            async def select(cap="execution.linux", **changes):
                answer = await client.call_tool(
                    "capability.inquire", {"capability": cap, "readQuery": query | changes}
                )
                assert not answer.is_error, answer.content
                return answer.structured_content["readSelection"]

            old = await select()
            assert old["scope"] == "verified_http_shape_only"
            assert old["standing"] == "unique"
            assert old["matches"] == ["execution.resolve"]
            blocked = {b["action"]: b for b in old["blocked"]}
            assert set(blocked) == {"execution.get", "execution.inspect"}
            assert blocked["execution.inspect"]["visibility"] == "absent"
            assert blocked["execution.inspect"]["missingInputs"] == ["operationRef"]
            assert set(blocked["execution.get"]["excessEffects"]) == {
                "reconcile",
                "mayDispatch",
                "opaque",
            }
            assert blocked["execution.get"]["visibility"] == "present"
            constrained = await select(
                predicate="owner.job_snapshot_observed", availableInputKeys=sorted(original)
            )
            assert constrained["standing"] == "blocked" and constrained["matches"] == []
            assert [b["action"] for b in constrained["blocked"]] == ["execution.inspect"]
            assert (await select(predicate="artifact.bytes_retrievable"))["standing"] == "no_match"
            mixed = await select(visibleActions=list(required), availableInputKeys=sorted(original))
            assert mixed["standing"] == "ambiguous"
            assert set(mixed["matches"]) == {"execution.inspect", "execution.resolve"}
            assert (
                await select(
                    "artifact.runtime", availableInputKeys=sorted(required["artifact.read"])
                )
            )["matches"] == ["artifact.read"]
            assert (await select(effectBudget=[]))["standing"] == "blocked"
            assert (await select(visibleActions=[]))["standing"] == "blocked"

            from jsonschema import Draft202012Validator

            from ordivon_gateway.contracts import CapabilityInquiryProjection

            validator = Draft202012Validator(tools["capability.inquire"].output_schema)
            clean = (
                await client.call_tool("capability.inquire", {"capability": "execution.linux"})
            ).structured_content
            validator.validate(clean)
            for patched in ({"capability": "execution.windows"}, {"owner_id": "runtime.windows"}):
                assert not validator.is_valid(clean | patched)
                with pytest.raises(ValueError):
                    CapabilityInquiryProjection.model_validate(clean | patched)
            checks = clean["inquiry"]["next_checks"]
            for item in checks:
                for key in ("effect", "direction", "purpose", "predicate"):
                    original_value = item[key]
                    item[key] = next(row[key] for row in checks if row[key] != original_value)
                    assert not validator.is_valid(clean), (item["action"], key)
                    with pytest.raises(ValueError):
                        CapabilityInquiryProjection.model_validate(clean)
                    item[key] = original_value
                if item.get("operation") is None:
                    continue
                original_op = item["operation"]
                for other in [None, *(row["operation"] for row in rows.values())]:
                    if other == original_op:
                        continue
                    item["operation"] = other
                    assert not validator.is_valid(clean)
                    with pytest.raises(ValueError):
                        CapabilityInquiryProjection.model_validate(clean)
                item["operation"] = original_op
            validator.validate(clean)
            assert (await select(expectedRouteDigest=clean["route_digest"]))["standing"] == "unique"
            stale = await select(expectedRouteDigest="sha256:" + "0" * 64)
            assert stale["standing"] == "route_changed" and not stale["matches"]

            from ordivon_gateway.contracts import ReadQuery, ReadSelection

            def subsets(values):
                return [list(xs) for k in range(len(values) + 1) for xs in combinations(values, k)]

            effects = ["read", "reconcile", "mayDispatch", "opaque"]
            all_keys = sorted(required["artifact.read"])
            for capability, names in [
                ("execution.linux", ["execution.resolve", "execution.inspect", "execution.get"]),
                ("artifact.runtime", ["artifact.read"]),
            ]:
                base = await client.call_tool("capability.inquire", {"capability": capability})
                projection = CapabilityInquiryProjection.model_validate(base.structured_content)
                assert projection.readSelection is None
                for visible in subsets(names):
                    for keys in subsets(all_keys):
                        for budget in subsets(effects):
                            selected = ReadSelection.select(
                                projection,
                                ReadQuery(
                                    visibleActions=visible,
                                    availableInputKeys=keys,
                                    effectBudget=budget,
                                ),
                            )
                            possible = {
                                name
                                for name in visible
                                if required[name] <= set(keys)
                                and "read" in budget
                                and (name != "execution.get" or len(budget) == len(effects))
                            }
                            assert set(selected.matches) == possible
                            assert {b.action for b in selected.blocked} == set(names) - possible
                            assert selected.standing == (
                                "blocked"
                                if not possible
                                else "unique"
                                if len(possible) == 1
                                else "ambiguous"
                            )

    asyncio.run(run())
