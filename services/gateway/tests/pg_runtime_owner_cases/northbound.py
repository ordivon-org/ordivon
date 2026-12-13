"""Actual northbound MCP journey and handoff to specialized recovery witnesses."""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from mcp import Client

from ordivon_gateway.contracts import ExecutionReceipt
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.upstream import McpOwnerCaller, OwnerCallError

from .execution import verify_cancellation
from .fence import verify_dispatch_gate, verify_stale_fence
from .recovery import verify_harness_reconciliation, verify_post_revoke_replay


async def verify_northbound(
    gateway: GatewayService,
    caller: McpOwnerCaller,
    psql: Callable[..., str],
    receipt: ExecutionReceipt,
    request_id: str,
    root: Path,
    harness_source: bool,
    issuer_bound: bool,
    dispatch_gate: bool,
    gate_enabled: Path,
    gate_ready: Path,
    gate_release: Path,
    verified_harness_source: Callable[..., dict],
    verify_ordinary_adapter: Callable[..., Awaitable[None]],
) -> None:
    async with Client(build_server(gateway), raise_exceptions=True) as agent:
        # Supply only the live connection and the original receipt. A candidate
        # has to satisfy the evidence goal before its real Owner is contacted.
        known = {
            "operationRef": receipt.operation_ref,
            "requestId": request_id,
            "capability": receipt.capability,
        }
        reply = await agent.call_tool(
            "capability.inquire",
            {
                "capability": receipt.capability,
                "readQuery": {
                    "visibleActions": [t.name for t in reversed((await agent.list_tools()).tools)],
                    "effectBudget": ["read"],
                    "arguments": known,
                    "predicate": "owner.job_snapshot_observed",
                },
            },
        )
        selection = reply.structured_content["readSelection"]
        assert selection["scope"] == "verified_http_arguments_only"
        assert selection["standing"] == "unique"
        (action,) = selection["matches"]
        snapshot = await agent.call_tool(action, known)
        assert not snapshot.is_error
        inspected = snapshot.structured_content
        assert inspected["operation_ref"] == receipt.operation_ref
        assert inspected["owner_id"] == receipt.owner_id
        assert inspected["native_id"] == receipt.native_id
        assert inspected["workspace_id"] == "ws-gateway-native"
        assert inspected["semantic_completion_evaluated"] is False
        assert inspected["attempts"] and "artifact_ids" not in inspected
        agent_request = request_id + "-agent"
        agent_output = "AGENT_VIA_GATEWAY_PG_" + agent_request
        # These are caller-declared reference bytes only. Native PG
        # preserves their identity; it cannot prove Harness issuer
        # currentness or grant Runtime physical execution rights.
        harness_fence = {
            "namespace": "ordivon.harness",
            "type": "dispatch_fence",
            "id": "fence:" + secrets.token_hex(12),
            "generation": "7",
            "digest": "sha256:" + secrets.token_hex(32),
        }
        harness_refs = [harness_fence]
        source_manifest = None
        source_owner_params: dict[str, object] = {}
        if harness_source:
            source_manifest = verified_harness_source(
                "prepare", ORDIVON_R22_EXEC_OUTPUT=agent_output
            )
            agent_request = source_manifest["clientRequestId"]
            harness_refs = source_manifest["foreignReferences"]
            assert len(harness_refs) == 4
            assert harness_refs[-1]["type"] == "dispatch_fence"
            assert source_manifest["fenceDigest"] == harness_refs[-1]["digest"]
            harness_fence = harness_refs[-1]
            original_execution = source_manifest["execution"]
            source_owner_params = {
                field: original_execution[field]
                for field in (
                    "cwdRelative",
                    "env",
                    "timeoutMs",
                    "stdoutLimitBytes",
                    "stderrLimitBytes",
                )
            }
            assert source_manifest["preparedRevision"] == int(harness_fence["generation"])
            print("R22_TRUE_HARNESS_PG_CAS_INTENT_FENCE_PREPARED")
        submitted = await agent.call_tool(
            "execution.submit",
            {
                "includeRequestId": True,
                "capability": "execution.linux",
                "requestId": agent_request,
                "workspaceId": "ws-gateway-native",
                "executable": "/usr/bin/printf",
                "args": [agent_output],
                "authorityReferences": harness_refs,
                **source_owner_params,
            },
        )
        assert not submitted.is_error, submitted.structured_content
        north = submitted.structured_content
        assert isinstance(north, dict), submitted
        north_ref = north["operation_ref"]
        if source_manifest is not None:
            lost = verified_harness_source(
                "unknown",
                ORDIVON_R22_EXPECT_RUN=source_manifest["runId"],
                ORDIVON_R22_EXPECT_REQUEST=agent_request,
                ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(harness_refs),
            )
            assert lost["standing"] == "UNKNOWN"
            print("R22_TRUE_HARNESS_PG_UNKNOWN_AFTER_OWNER_SUBMIT")
        replay = await agent.call_tool(
            "execution.submit",
            {
                "capability": "execution.linux",
                "requestId": agent_request,
                "workspaceId": "ws-gateway-native",
                "executable": "/usr/bin/printf",
                "args": [agent_output],
                "authorityReferences": harness_refs,
                **source_owner_params,
            },
        )
        assert not replay.is_error, replay.structured_content
        assert replay.structured_content["operation_ref"] == north_ref
        if source_manifest is not None:
            # Exact original request identity includes the enforceable
            # stdout/stderr byte ceilings. No new Job may appear if
            # the same key now requests a larger output allowance.
            with pytest.raises(OwnerCallError):
                await gateway.execution_submit(
                    capability="execution.linux",
                    request_id=agent_request,
                    workspace_id="ws-gateway-native",
                    executable="/usr/bin/printf",
                    args=[agent_output],
                    cwd_relative=source_owner_params["cwdRelative"],
                    env=source_owner_params["env"],
                    timeout_ms=source_owner_params["timeoutMs"],
                    stdout_limit_bytes=source_owner_params["stdoutLimitBytes"] + 1,
                    stderr_limit_bytes=source_owner_params["stderrLimitBytes"],
                    authority_references=harness_refs,
                )
            print("R22_CHANGED_OUTPUT_LIMIT_SAME_REQUEST_ID_CONFLICTS_NO_REDISPATCH")
        # A different fence generation cannot reuse one committed
        # Job's idempotent clientRequestId.
        with pytest.raises(OwnerCallError):
            await gateway.execution_submit(
                capability="execution.linux",
                request_id=agent_request,
                workspace_id="ws-gateway-native",
                executable="/usr/bin/printf",
                args=[agent_output],
                authority_references=[
                    *harness_refs[:-1],
                    {**harness_fence, "generation": "99"},
                ],
                cwd_relative=source_owner_params.get("cwdRelative", "."),
                env=source_owner_params.get("env"),
                timeout_ms=source_owner_params.get("timeoutMs"),
                stdout_limit_bytes=source_owner_params.get("stdoutLimitBytes"),
                stderr_limit_bytes=source_owner_params.get("stderrLimitBytes"),
            )
        committed_plan = json.loads(
            psql(
                "SELECT execution_plan_json FROM fresh.jobs "
                f"WHERE principal='pg-consumer' AND client_request_id='{agent_request}'"
            ).strip()
        )
        assert committed_plan["foreignReferences"] == harness_refs
        assert (
            psql(
                "SELECT count(*) FROM fresh.jobs "
                f"WHERE principal='pg-consumer' AND client_request_id='{agent_request}'"
            ).strip()
            == "1"
        )
        found = await agent.call_tool(
            "execution.resolve",
            {"capability": "execution.linux", "requestId": agent_request},
        )
        assert not found.is_error
        assert found.structured_content["operation_ref"] == north_ref
        visible = [t.name for t in (await agent.list_tools()).tools]

        async def bind(capability, evidence, predicate, **extra):
            response = await agent.call_tool(
                "capability.inquire",
                {
                    "capability": capability,
                    "readQuery": {
                        "visibleActions": visible,
                        "effectBudget": ["read"],
                        "predicate": predicate,
                        "receipt": evidence,
                        **extra,
                    },
                },
            )
            assert not response.is_error
            return response.structured_content["readSelection"]

        choice = await bind(north["capability"], north, "owner.job_snapshot_observed")
        recovered = await bind(
            found.structured_content["capability"],
            found.structured_content,
            "owner.job_snapshot_observed",
        )
        assert choice == recovered and choice["standing"] == "unique"
        call = choice["proposal"]
        observed = await agent.call_tool(call["name"], call["arguments"])
        assert observed.structured_content["native_id"] == north["native_id"]
        assert not observed.structured_content["semantic_completion_evaluated"]
        for _ in range(20):
            got = await agent.call_tool(
                "execution.get",
                {
                    "operationRef": north_ref,
                    "capability": north["capability"],
                    "requestId": agent_request,
                    "includeRequestId": True,
                    "waitMs": 1500,
                },
            )
            assert not got.is_error, (
                f"Owner job.observe refused current native Job: {got.structured_content}"
            )
            if got.structured_content["terminal"]:
                break
        assert got.structured_content["terminal"]
        assert got.structured_content["exit_code"] == 0
        assert got.structured_content["artifact_projection_complete"]
        # PostgreSQL's native evidence model is a frozen Job plan
        # plus exact Attempt-bound execution_result/stdio artifacts.
        # The separate SQLite legacy terminal_evidence artifact is
        # not produced by the PG Runner; do not invent that surface.
        native_job_id = psql(
            "SELECT job_id FROM fresh.jobs "
            f"WHERE principal='pg-consumer' AND client_request_id='{agent_request}'"
        ).strip()
        native_results = psql(
            "SELECT count(*) FROM fresh.artifacts r JOIN fresh.jobs j "
            "ON j.job_id=r.job_id "
            f"WHERE j.client_request_id='{agent_request}' AND r.kind='execution_result'"
        ).strip()
        assert native_results == "1", "terminal result must be committed as a PG Artifact"
        found_bytes = False
        terminal_result_seen = False
        inventory = got.structured_content["artifact_ids"]
        art = await bind("artifact.runtime", got.structured_content, "artifact.bytes_retrievable")
        if len(inventory) > 1:
            assert art["blocked"][0]["bindingIssue"] == "ambiguous" and not art.get("proposal")
            art = await bind(
                "artifact.runtime",
                got.structured_content,
                "artifact.bytes_retrievable",
                artifactId=inventory[0],
            )
        first = art["proposal"]
        assert first["arguments"]["artifactId"] == inventory[0]
        bound_chunk = await agent.call_tool(first["name"], first["arguments"])
        assert bound_chunk.structured_content["operation_ref"] == north_ref
        for artifact_id in inventory:
            chunk = await agent.call_tool(
                "artifact.read",
                # A validated RunnerResult can exceed 1 KiB; a partial
                # JSON prefix is not a missing terminal artifact.
                {"operationRef": north_ref, "artifactId": artifact_id, "maxBytes": 65536},
            )
            assert not chunk.is_error
            if artifact_id == inventory[0]:
                assert (
                    chunk.structured_content["digest"] == bound_chunk.structured_content["digest"]
                )
                assert bound_chunk.structured_content["content"].startswith(
                    chunk.structured_content["content"]
                )
            data = chunk.structured_content["content"]
            found_bytes |= agent_output in data
            try:
                artifact_json = json.loads(data)
            except TypeError, ValueError:
                continue
            if (
                isinstance(artifact_json, dict)
                and artifact_json.get("jobId")
                and "finishedUnixMs" in artifact_json
                and "status" in artifact_json
            ):
                # PG registers different JSON evidence artifacts;
                # RunnerResult is precisely the finished, status-bearing
                # result, not the source-observation or start record.
                assert artifact_json["jobId"] == native_job_id
                assert artifact_json.get("attemptId", "").startswith("attempt-")
                assert artifact_json.get("exitCode") == 0
                terminal_result_seen = True
        assert found_bytes, "northbound MCP must retain actual Runner stdout"
        assert terminal_result_seen, (
            "Gateway artifact.read must retain PG's validated native Runner "
            "terminal result, bound to the same durably committed Job identity"
        )
        committed_after_terminal = json.loads(
            psql(
                "SELECT execution_plan_json FROM fresh.jobs "
                f"WHERE principal='pg-consumer' AND client_request_id='{agent_request}'"
            ).strip()
        )
        assert committed_after_terminal["foreignReferences"] == harness_refs
        if source_manifest is not None:
            settled = await verify_harness_reconciliation(
                agent,
                agent_request,
                committed_after_terminal,
                got,
                harness_refs,
                issuer_bound,
                native_job_id,
                north_ref,
                psql,
                receipt,
                root,
                source_manifest,
                verified_harness_source,
                verify_ordinary_adapter,
            )

        if (
            source_manifest is not None
            and os.getenv("ORDIVON_GATEWAY_PG_E2E_POST_REVOKE_REPLAY") == "1"
        ):
            await verify_post_revoke_replay(
                agent,
                agent_output,
                agent_request,
                committed_after_terminal,
                gateway,
                harness_refs,
                north_ref,
                psql,
                settled,
                source_manifest,
                source_owner_params,
                verified_harness_source,
            )

        if harness_source and os.getenv("ORDIVON_GATEWAY_PG_E2E_STALE_FENCE_FALSIFY") == "1":
            await verify_stale_fence(agent, psql, verified_harness_source)

        if dispatch_gate:
            await verify_dispatch_gate(
                agent, psql, verified_harness_source, gate_enabled, gate_ready, gate_release
            )
        await verify_cancellation(gateway, caller, request_id)
