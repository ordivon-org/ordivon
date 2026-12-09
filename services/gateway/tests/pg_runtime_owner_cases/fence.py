"""Native stale-fence and dispatch-time revocation falsifiers."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

from mcp import Client


async def verify_stale_fence(
    agent: Client, psql: Callable[..., str], verified_harness_source: Callable[..., dict]
) -> None:
    # Negative control: source qualifies a real Fence, then
    # a new durable Run revision supersedes it BEFORE sending.
    # The PG Owner preserves the stale reference only as
    # metadata; it does not yet consult the Harness issuer.
    stale_output = "R22_STALE_FENCE_PHYSICAL_COUNTEREXAMPLE"
    stale_source = verified_harness_source("prepare", ORDIVON_R22_EXEC_OUTPUT=stale_output)
    stale_refs = stale_source["foreignReferences"]
    superseded = verified_harness_source(
        "supersede",
        ORDIVON_R22_EXPECT_RUN=stale_source["runId"],
        ORDIVON_R22_EXPECT_REQUEST=stale_source["clientRequestId"],
        ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(stale_refs),
    )
    assert superseded["standing"] == ("FENCE_SUPERSEDED_BY_DURABLE_RUN_REVISION")
    assert superseded["currentRevision"] > superseded["preparedRevision"]
    stale_result = await agent.call_tool(
        "execution.submit",
        {
            "capability": "execution.linux",
            "requestId": stale_source["clientRequestId"],
            "workspaceId": "ws-gateway-native",
            "executable": "/usr/bin/printf",
            "args": [stale_output],
            "authorityReferences": stale_refs,
            **{
                field: stale_source["execution"][field]
                for field in (
                    "cwdRelative",
                    "env",
                    "timeoutMs",
                    "stdoutLimitBytes",
                    "stderrLimitBytes",
                )
            },
        },
    )
    # This is an EXISTING SECURITY/CONSISTENCY GAP, not
    # an expected authorization contract or a passing Fence.
    assert not stale_result.is_error, (
        "Runtime unexpectedly acquired live Harness issuer"
        " validation without an issuer admission channel"
    )
    stale_ref = stale_result.structured_content["operation_ref"]
    for _ in range(20):
        stale_observed = await agent.call_tool(
            "execution.get",
            {"operationRef": stale_ref, "waitMs": 1500},
        )
        assert not stale_observed.is_error
        if stale_observed.structured_content["terminal"]:
            break
    assert stale_observed.structured_content["terminal"]
    assert stale_observed.structured_content["exit_code"] == 0
    stale_plan = json.loads(
        psql(
            "SELECT execution_plan_json FROM fresh.jobs "
            "WHERE principal='pg-consumer' "
            f"AND client_request_id='{stale_source['clientRequestId']}'"
        ).strip()
    )
    assert stale_plan["foreignReferences"] == stale_refs
    assert stale_plan["args"] == [stale_output]
    print(
        "R22_P0_STALE_HARNESS_FENCE_ADMITTED_AND_PHYSICALLY_EXECUTED_BY_METADATA_ONLY_NATIVE_OWNER"
    )


async def verify_dispatch_gate(
    agent: Client,
    psql: Callable[..., str],
    verified_harness_source: Callable[..., dict],
    gate_enabled: Path,
    gate_ready: Path,
    gate_release: Path,
) -> None:
    # Distinct from the existing R22 negative control (revoke
    # BEFORE Job admission). Here native PG must have committed
    # DISPATCH_ISSUED, and systemd has launched its runner
    # wrapper, before the genuine Harness issuer revokes.
    # This falsifies a *spawn-current* requirement. It does
    # not falsify a weaker admission-only authorization policy.
    post_dispatch_output = "R24_EFFECT_STARTED_AFTER_ISSUER_REVOCATION"
    live = verified_harness_source("prepare", ORDIVON_R22_EXEC_OUTPUT=post_dispatch_output)
    frozen = live["execution"]
    gate_enabled.touch()
    pending_get = None
    try:
        # Native Runtime may enter dispatch while accepting
        # workspace.exec or later during job.observe. Do not
        # deadlock a single MCP submit on our controlled
        # systemd-run barrier; drive progress asynchronously.
        submit_task = asyncio.create_task(
            agent.call_tool(
                "execution.submit",
                {
                    "capability": "execution.linux",
                    "requestId": live["clientRequestId"],
                    "workspaceId": "ws-gateway-native",
                    "executable": "/usr/bin/printf",
                    "args": [post_dispatch_output],
                    "context": "trusted_local",
                    "authorityReferences": live["foreignReferences"],
                    **{
                        field: frozen[field]
                        for field in (
                            "cwdRelative",
                            "env",
                            "timeoutMs",
                            "stdoutLimitBytes",
                            "stderrLimitBytes",
                        )
                    },
                },
            )
        )
        for _ in range(300):
            if gate_ready.exists():
                break
            if submit_task.done():
                # A completed admission may have deferred
                # native dispatch to the first owner observe.
                admitted = await submit_task
                assert not admitted.is_error, admitted.structured_content
                if pending_get is None or pending_get.done():
                    if pending_get is not None:
                        prior = await pending_get
                        assert not prior.is_error, prior.structured_content
                    pending_get = asyncio.create_task(
                        agent.call_tool(
                            "execution.get",
                            {
                                "operationRef": admitted.structured_content["operation_ref"],
                                "waitMs": 1500,
                            },
                        )
                    )
            await asyncio.sleep(0.05)
        assert gate_ready.exists(), (
            "native Runtime never reached the post-DISPATCH_ISSUED pre-systemd-run barrier"
        )
        gated_job = psql(
            "SELECT job_id FROM fresh.jobs "
            "WHERE principal='pg-consumer' "
            f"AND client_request_id='{live['clientRequestId']}'"
        ).strip()
        assert gated_job.startswith("job-")
        dispatch_count = psql(
            "SELECT count(*) FROM fresh.job_events "
            f"WHERE job_id='{gated_job}' AND event_type='DISPATCH_ISSUED'"
        ).strip()
        assert dispatch_count == "1", "must record exactly one durable dispatch before revocation"
        assert (
            psql(
                "SELECT count(*) FROM fresh.job_events "
                f"WHERE job_id='{gated_job}' AND event_type='JOB_TERMINAL'"
            ).strip()
            == "0"
        ), "systemd-run has NOT yet launched the real native Runner"
        revoked = verified_harness_source(
            "supersede",
            ORDIVON_R22_EXPECT_RUN=live["runId"],
            ORDIVON_R22_EXPECT_REQUEST=live["clientRequestId"],
            ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(live["foreignReferences"]),
        )
        assert revoked["standing"] == "FENCE_SUPERSEDED_BY_DURABLE_RUN_REVISION"
        assert revoked["currentRevision"] == revoked["preparedRevision"] + 1
        print("R24_REAL_PG_DISPATCH_COMMITTED_BEFORE_ISSUER_REVOCATION")
    finally:
        # Resume the unchanged real systemd-run and real
        # attested native Runner even when assertion fails.
        gate_release.touch()
    gated = await submit_task
    assert not gated.is_error, gated.structured_content
    if pending_get is not None:
        # An in-flight read may have driven the dispatch.
        pending = await pending_get
        assert not pending.is_error, pending.structured_content
    assert gated.structured_content["native_id"] == gated_job
    for _ in range(35):
        finished = await agent.call_tool(
            "execution.get",
            {
                "operationRef": gated.structured_content["operation_ref"],
                "waitMs": 1500,
            },
        )
        assert not finished.is_error, finished.structured_content
        if finished.structured_content["terminal"]:
            break
    assert finished.structured_content["terminal"]
    assert finished.structured_content["exit_code"] == 0
    recorded_effect = False
    for artifact_id in finished.structured_content["artifact_ids"]:
        chunk = await agent.call_tool(
            "artifact.read",
            {
                "operationRef": gated.structured_content["operation_ref"],
                "artifactId": artifact_id,
                "maxBytes": 65_536,
            },
        )
        assert not chunk.is_error
        recorded_effect |= post_dispatch_output in chunk.structured_content["content"]
    assert recorded_effect, "must prove native target bytes occurred AFTER issuer Run revocation"
    # Revocation must not silently turn exact identity
    # resolution into a second physical dispatch. A future
    # issuer-based policy must distinguish original COMMITTED
    # operation replay from admission of a new effect.
    replay_after_revocation = await agent.call_tool(
        "execution.submit",
        {
            "capability": "execution.linux",
            "requestId": live["clientRequestId"],
            "workspaceId": "ws-gateway-native",
            "executable": "/usr/bin/printf",
            "args": [post_dispatch_output],
            "context": "trusted_local",
            "authorityReferences": live["foreignReferences"],
            **{
                field: frozen[field]
                for field in (
                    "cwdRelative",
                    "env",
                    "timeoutMs",
                    "stdoutLimitBytes",
                    "stderrLimitBytes",
                )
            },
        },
    )
    assert not replay_after_revocation.is_error
    assert replay_after_revocation.structured_content["native_id"] == gated_job
    assert (
        psql(
            "SELECT count(*) FROM fresh.job_events "
            f"WHERE job_id='{gated_job}' AND event_type='DISPATCH_ISSUED'"
        ).strip()
        == "1"
    )
    assert (
        psql(
            "SELECT count(*) FROM fresh.jobs "
            f"WHERE principal='pg-consumer' "
            f"AND client_request_id='{live['clientRequestId']}'"
        ).strip()
        == "1"
    )
    print("R24_P0_SPAWN_CURRENT_NOT_ENFORCED_AFTER_DISPATCH_ISSUED")
