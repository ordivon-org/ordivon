"""Issuer admission, principal isolation, replay and native source-currentness scenarios."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from mcp import Client

from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.upstream import McpOwnerCaller, OwnerCallError


async def verify_issuer_contract(
    gateway: GatewayService,
    caller: McpOwnerCaller,
    psql: Callable[..., str],
    verified_harness_source: Callable[..., dict],
    issuer_isolated: bool,
    dispatch_gate: bool,
    gate_enabled: Path,
    gate_ready: Path,
    gate_release: Path,
    root: Path,
    source_root: Path,
    verify_issuer_adapter: Callable[..., Awaitable[None]],
) -> None:
    async with Client(build_server(gateway), raise_exceptions=True) as agent:

        def native_request(source: dict) -> dict:
            return {
                "capability": ("execution.harness" if issuer_isolated else "execution.linux"),
                "requestId": source["clientRequestId"],
                "workspaceId": "ws-gateway-native",
                "executable": "/usr/bin/printf",
                "args": [source["execution"]["args"][0]],
                "authorityReferences": source["foreignReferences"],
                **{
                    field: source["execution"][field]
                    for field in (
                        "cwdRelative",
                        "env",
                        "timeoutMs",
                        "stdoutLimitBytes",
                        "stderrLimitBytes",
                    )
                },
            }

        valid_source = verified_harness_source(
            "prepare", ORDIVON_R22_EXEC_OUTPUT="R25_VALID_ISSUER_PG_NATIVE"
        )
        # This disposable cluster explicitly permits the Runtime
        # app PG role to lock/read issuer Run rows. A production
        # deployment should use a narrower issuer-defined
        # SECURITY DEFINER verification function/grant, not grant
        # arbitrary table UPDATE privilege to the Runtime role.
        psql(
            "GRANT USAGE ON SCHEMA harness_r22_source TO runtime_app; "
            "GRANT EXECUTE ON FUNCTION "
            "harness_r22_source.harness_current_dispatch_cut(text,bigint,text) "
            "TO runtime_app"
        )
        assert (
            psql(
                "SELECT has_table_privilege('runtime_app','harness_r22_source.runs','UPDATE')"
            ).strip()
            == "f"
        )
        assert (
            psql(
                "SELECT has_table_privilege('runtime_app','harness_r22_source.objects','SELECT')"
            ).strip()
            == "f"
        )
        valid = await agent.call_tool("execution.submit", native_request(valid_source))
        assert not valid.is_error, valid.structured_content
        actual_job = valid.structured_content["native_id"]
        for _ in range(30):
            observed = await agent.call_tool(
                "execution.get",
                {
                    "operationRef": valid.structured_content["operation_ref"],
                    "waitMs": 1500,
                },
            )
            if observed.is_error:
                print(
                    "R25_SOURCE_ADMISSION_NATIVE_OBSERVE_ERROR",
                    json.dumps(observed.structured_content, sort_keys=True),
                    flush=True,
                )
            assert not observed.is_error, observed.structured_content
            if observed.structured_content["terminal"]:
                break
        assert observed.structured_content["terminal"]
        assert observed.structured_content["exit_code"] == 0, {
            key: observed.structured_content.get(key)
            for key in (
                "state",
                "attempt_state",
                "execution_disposition",
                "exit_code",
                "delivery_disposition",
            )
        }
        assert psql(f"SELECT count(*) FROM fresh.jobs WHERE job_id='{actual_job}'").strip() == "1"
        print("R25_SAME_PG_ISSUER_CURRENT_NEW_NATIVE_JOB_ADMITTED")

        if issuer_isolated:
            bound_ref = valid.structured_content["operation_ref"]
            assert bound_ref == f"ordivon-exec:v1:runtime.harness:{actual_job}"
            resolved_owner = await gateway.execution_resolve(
                capability="execution.harness",
                request_id=valid_source["clientRequestId"],
            )
            assert resolved_owner.native_id == actual_job
            assert resolved_owner.operation_ref == bound_ref
            assert resolved_owner.workspace_id == "ws-gateway-native"
            fetched = await gateway.execution_get(bound_ref, wait_ms=0)
            assert fetched.native_id == actual_job
            assert fetched.capability == "execution.harness"
            assert fetched.terminal is True
            assert fetched.execution_disposition == "succeeded"
            assert fetched.artifact_ids
            chunks = [
                await gateway.artifact_read(bound_ref, artifact_id, max_bytes=65536)
                for artifact_id in fetched.artifact_ids
            ]
            assert all(chunk.native_id == actual_job for chunk in chunks)
            assert any("R25_VALID_ISSUER_PG_NATIVE" in chunk.content for chunk in chunks)
            print("R26_AUTHENTICATED_GATEWAY_RECOVERY_AND_ARTIFACT_REAL_OWNER")

        if issuer_isolated:
            # A terminal Runner Job is not a DomainResult. Exercise
            # the existing UNKNOWN→Owner Receipt journal consumer
            # against the independently authenticated Harness PG Job.
            original_refs = json.dumps(valid_source["foreignReferences"])
            lost_response = verified_harness_source(
                "unknown",
                ORDIVON_R22_EXPECT_RUN=valid_source["runId"],
                ORDIVON_R22_EXPECT_REQUEST=valid_source["clientRequestId"],
                ORDIVON_R22_EXPECT_REFS_JSON=original_refs,
            )
            assert lost_response["standing"] == "UNKNOWN"
            verified_owner_result = await caller.call_tool(
                "runtime.harness",
                "job.get",
                {"jobId": actual_job},
            )
            assert verified_owner_result["job"]["jobId"] == actual_job
            assert (
                verified_owner_result["job"]["clientRequestId"] == (valid_source["clientRequestId"])
            )
            assert verified_owner_result["job"]["resolution"] == "succeeded"
            assert verified_owner_result["job"]["semanticCompletionEvaluated"] is False
            assert verified_owner_result["attempts"][-1]["exitCode"] == 0
            # Source SQL is authoritative for physical dispatch.
            # Inspection.episodes is a bounded diagnostic and may
            # report 0 even when PG events retain DISPATCH_ISSUED.
            assert (
                psql(
                    "SELECT count(*) FROM fresh.job_events "
                    f"WHERE job_id='{actual_job}' AND event_type='DISPATCH_ISSUED'"
                ).strip()
                == "1"
            )
            # The native observation is the actual Owner Receipt;
            # inspection corroborates exact identity and attempts.
            native_observed = await caller.call_tool(
                "runtime.harness",
                "job.observe",
                {"jobId": actual_job, "waitMs": 0},
            )
            assert native_observed["jobId"] == actual_job
            assert native_observed["executionTerminal"] is True
            assert native_observed["deliveryDisposition"] == "committed"
            assert native_observed["exitCode"] == 0
            reconciled = verified_harness_source(
                "reconcile",
                ORDIVON_R22_EXPECT_RUN=valid_source["runId"],
                ORDIVON_R22_EXPECT_REQUEST=valid_source["clientRequestId"],
                ORDIVON_R22_EXPECT_REFS_JSON=original_refs,
                ORDIVON_R22_OWNER_JOB=actual_job,
                ORDIVON_R22_OWNER_OBSERVATION=json.dumps(
                    {
                        "jobId": actual_job,
                        "clientRequestId": verified_owner_result["job"]["clientRequestId"],
                        "executionTerminal": native_observed["executionTerminal"],
                        "deliveryDisposition": native_observed["deliveryDisposition"],
                        "exitCode": native_observed["exitCode"],
                    }
                ),
                ORDIVON_R22_OWNER_PRINCIPAL="harness-native-test",
            )
            assert reconciled["standing"] == "OWNER_CONFIRMED_RECEIPT"
            assert reconciled["jobId"] == actual_job
            assert reconciled["dispatchCount"] == 1
            assert reconciled["semanticCompletionEvaluated"] is False
            assert reconciled["previousReceiptDigest"] == lost_response["receiptDigest"]
            print("R26_AUTHENTICATED_SOURCE_UNKNOWN_TO_OWNER_RECEIPT_NO_DOMAIN_SUCCESS")
            # Native PG principal is credential-bound, not a
            # request field. A normal Runtime bearer must not read
            # the Harness-profile Job, even with its actual Job ID.
            with pytest.raises(OwnerCallError):
                await caller.call_tool("runtime.linux", "job.get", {"jobId": actual_job})
            print("R26_CROSS_PRINCIPAL_JOB_READ_REJECTED")
            await verify_issuer_adapter(agent, source_root, psql, valid_source, actual_job)

        # Source revision changes AFTER original COMMIT. Historical
        # exact replay still resolves the same Job, not a new effect.
        advanced = verified_harness_source(
            "supersede",
            ORDIVON_R22_EXPECT_RUN=valid_source["runId"],
            ORDIVON_R22_EXPECT_REQUEST=valid_source["clientRequestId"],
            ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(valid_source["foreignReferences"]),
            **({"ORDIVON_R24_POST_RECEIPT_REVOKE": "1"} if issuer_isolated else {}),
        )
        assert advanced["currentRevision"] > advanced["preparedRevision"]
        replay = await agent.call_tool("execution.submit", native_request(valid_source))
        assert not replay.is_error, replay.structured_content
        assert replay.structured_content["native_id"] == actual_job
        assert (
            psql(
                "SELECT count(*) FROM fresh.job_events "
                f"WHERE job_id='{actual_job}' AND event_type='DISPATCH_ISSUED'"
            ).strip()
            == "1"
        )
        print("R25_ISSUER_REVOKED_HISTORICAL_EXACT_JOB_REPLAY_NO_REDISPATCH")

        stale_source = verified_harness_source(
            "prepare", ORDIVON_R22_EXEC_OUTPUT="R25_INVALID_REVOKED"
        )
        invalid_rev = verified_harness_source(
            "supersede",
            ORDIVON_R22_EXPECT_RUN=stale_source["runId"],
            ORDIVON_R22_EXPECT_REQUEST=stale_source["clientRequestId"],
            ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(stale_source["foreignReferences"]),
        )
        assert invalid_rev["currentRevision"] > invalid_rev["preparedRevision"]
        rejected = await agent.call_tool("execution.submit", native_request(stale_source))
        assert rejected.is_error, rejected.structured_content
        assert rejected.structured_content["error"]["code"] == "AUTHORIZATION_DENIED"
        assert (
            psql(
                "SELECT count(*) FROM fresh.jobs "
                f"WHERE client_request_id='{stale_source['clientRequestId']}'"
            ).strip()
            == "0"
        )
        print("R25_SAME_PG_REVOKED_ISSUER_REJECTED_BEFORE_NEW_NATIVE_JOB")

        stopped_source = verified_harness_source(
            "prepare", ORDIVON_R22_EXEC_OUTPUT="R25_STOPPED_ISSUER"
        )
        stopped_step = verified_harness_source(
            "supersede",
            ORDIVON_R25_SOURCE_STOP="1",
            ORDIVON_R22_EXPECT_RUN=stopped_source["runId"],
            ORDIVON_R22_EXPECT_REQUEST=stopped_source["clientRequestId"],
            ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(stopped_source["foreignReferences"]),
        )
        assert stopped_step["currentRevision"] > stopped_step["preparedRevision"]
        stopped = await agent.call_tool("execution.submit", native_request(stopped_source))
        assert stopped.is_error
        assert stopped.structured_content["error"]["code"] == "AUTHORIZATION_DENIED"
        assert (
            psql(
                "SELECT count(*) FROM fresh.jobs "
                f"WHERE client_request_id='{stopped_source['clientRequestId']}'"
            ).strip()
            == "0"
        )
        print("R25_SAME_PG_TERMINAL_RUN_REJECTED_BEFORE_NEW_NATIVE_JOB")

        absent_run_source = verified_harness_source(
            "prepare", ORDIVON_R22_EXEC_OUTPUT="R25_MISSING_RUN_REFERENCE"
        )
        without_run = native_request(absent_run_source)
        without_run["authorityReferences"] = [
            item for item in absent_run_source["foreignReferences"] if item["type"] != "harness_run"
        ]
        absent = await agent.call_tool("execution.submit", without_run)
        assert absent.is_error
        assert absent.structured_content["error"]["code"] == "AUTHORIZATION_DENIED"
        assert (
            psql(
                "SELECT count(*) FROM fresh.jobs "
                f"WHERE client_request_id='{absent_run_source['clientRequestId']}'"
            ).strip()
            == "0"
        )
        print("R25_UNVERIFIABLE_ISSUER_REFERENCE_FAILS_CLOSED")

        changed_args_source = verified_harness_source(
            "prepare", ORDIVON_R22_EXEC_OUTPUT="R25_AUTHORIZED_ORIGINAL"
        )
        forged_execution = native_request(changed_args_source)
        forged_execution["args"] = ["R25_UNAUTHORIZED_CHANGED_EXECUTION"]
        changed_args = await agent.call_tool("execution.submit", forged_execution)
        assert changed_args.is_error, (
            "issuer currentness alone must NEVER authorize changed native physical bytes"
        )
        assert changed_args.structured_content["error"]["code"] == "AUTHORIZATION_DENIED"
        assert (
            psql(
                "SELECT count(*) FROM fresh.jobs "
                f"WHERE client_request_id='{changed_args_source['clientRequestId']}'"
            ).strip()
            == "0"
        )
        print("R25_ISSUER_ORIGINAL_NATIVE_REQUEST_BYTES_BOUND")

        # A well-shaped foreign Reference cannot conjure source
        # authorization for an absent Run or expired Fence.
        expired_source = verified_harness_source(
            "prepare",
            ORDIVON_R22_EXEC_OUTPUT="R25_EXPIRED_ISSUER",
            ORDIVON_R25_EXPIRED_ISSUER="1",
        )
        expired = await agent.call_tool("execution.submit", native_request(expired_source))
        assert expired.is_error, expired.structured_content
        assert expired.structured_content["error"]["code"] == "AUTHORIZATION_DENIED"
        assert (
            psql(
                "SELECT count(*) FROM fresh.jobs "
                f"WHERE client_request_id='{expired_source['clientRequestId']}'"
            ).strip()
            == "0"
        )
        print("R25_SAME_PG_EXPIRED_ISSUER_REJECTED_BEFORE_NEW_NATIVE_JOB")

        # Race against an independently COMMITTING source writer.
        racing_source = verified_harness_source(
            "prepare", ORDIVON_R22_EXEC_OUTPUT="R25_REVOCATION_RACE"
        )
        txn_ready = root / "r25-issuer-writer-uncommitted"
        txn_release = root / "r25-issuer-writer-commit"
        src_script = (
            source_root
            / "harness/rust-migration/consumer-acceptance"
            / "real_pg_fenced_gateway_supersede.py"
        )
        writer_env = {
            **os.environ,
            "PYTHONPATH": str(source_root / "harness/src"),
            "ORDIVON_R22_HARNESS_PG_DSN": (f"host={root} port=5432 dbname=postgres user=postgres"),
            "ORDIVON_R25_REAL_EPOCH_ISSUER": "1",
            "ORDIVON_R22_EXPECT_RUN": racing_source["runId"],
            "ORDIVON_R22_EXPECT_REQUEST": racing_source["clientRequestId"],
            "ORDIVON_R22_EXPECT_REFS_JSON": json.dumps(racing_source["foreignReferences"]),
            "ORDIVON_R25_REVOKE_PENDING": str(txn_ready),
            "ORDIVON_R25_REVOKE_RELEASE": str(txn_release),
        }
        writer = subprocess.Popen(
            [os.environ["ORDIVON_GATEWAY_PG_E2E_HARNESS_PYTHON"], str(src_script)],
            env=writer_env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            for _ in range(300):
                if txn_ready.exists() or writer.poll() is not None:
                    break
                await asyncio.sleep(0.025)
            assert txn_ready.exists(), "issuer writer never acquired real PG row lock"
            assert writer.poll() is None
            race_submit = asyncio.create_task(
                agent.call_tool("execution.submit", native_request(racing_source))
            )
            await asyncio.sleep(0.1)
            assert not race_submit.done(), (
                "new native Job bypassed uncommitted issuer revision row lock"
            )
            assert (
                psql(
                    "SELECT count(*) FROM fresh.jobs "
                    f"WHERE client_request_id='{racing_source['clientRequestId']}'"
                ).strip()
                == "0"
            )
            txn_release.touch()
            rejected_race = await race_submit
            assert rejected_race.is_error, rejected_race.structured_content
            assert (
                psql(
                    "SELECT count(*) FROM fresh.jobs "
                    f"WHERE client_request_id='{racing_source['clientRequestId']}'"
                ).strip()
                == "0"
            )
            print("R25_REAL_PG_CONCURRENT_REVISION_WRITE_SERIALIZED_WITH_NEW_JOB")
        finally:
            txn_release.touch()
            writer.communicate(timeout=24)
        assert writer.returncode == 0, "source PG writer did not commit"
        if issuer_isolated and dispatch_gate:
            # Concrete CEGAR negative: qualified issuer admission is
            # not a guarantee that authorization remains current at
            # the later physical systemd-run spawn. This branch must
            # execute before the issuer-bound scenario returns.
            late_output = "R24_ISSUER_ON_SPAWNED_AFTER_REVOCATION"
            late = verified_harness_source("prepare", ORDIVON_R22_EXEC_OUTPUT=late_output)
            gate_enabled.touch()
            submission = asyncio.create_task(
                agent.call_tool("execution.submit", native_request(late))
            )
            pending_get = None
            try:
                for _ in range(300):
                    if gate_ready.exists():
                        break
                    if submission.done():
                        submitted = await submission
                        assert not submitted.is_error, submitted.structured_content
                        if pending_get is None or pending_get.done():
                            if pending_get is not None:
                                prior = await pending_get
                                assert not prior.is_error, prior.structured_content
                            pending_get = asyncio.create_task(
                                agent.call_tool(
                                    "execution.get",
                                    {
                                        "operationRef": submitted.structured_content[
                                            "operation_ref"
                                        ],
                                        "waitMs": 1500,
                                    },
                                )
                            )
                    await asyncio.sleep(0.05)
                assert gate_ready.exists(), (
                    "authenticated Harness Job did not reach the native post-DISPATCH_ISSUED gate"
                )
                late_job = psql(
                    "SELECT job_id FROM fresh.jobs "
                    "WHERE principal='harness-native-test' "
                    f"AND client_request_id='{late['clientRequestId']}'"
                ).strip()
                assert late_job.startswith("job-")
                assert (
                    psql(
                        "SELECT count(*) FROM fresh.job_events "
                        f"WHERE job_id='{late_job}' AND event_type='DISPATCH_ISSUED'"
                    ).strip()
                    == "1"
                )
                assert (
                    psql(
                        "SELECT count(*) FROM fresh.job_events "
                        f"WHERE job_id='{late_job}' AND event_type='JOB_TERMINAL'"
                    ).strip()
                    == "0"
                )
                superseded = verified_harness_source(
                    "supersede",
                    ORDIVON_R22_EXPECT_RUN=late["runId"],
                    ORDIVON_R22_EXPECT_REQUEST=late["clientRequestId"],
                    ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(late["foreignReferences"]),
                )
                assert superseded["standing"] == ("FENCE_SUPERSEDED_BY_DURABLE_RUN_REVISION")
                print("R24_ISSUER_ON_DISPATCH_COMMITTED_BEFORE_REVOCATION")
            finally:
                # Never strand a native systemd Job on a failed test.
                gate_release.touch()
            submitted = await submission
            assert not submitted.is_error, submitted.structured_content
            assert submitted.structured_content["native_id"] == late_job
            if pending_get is not None:
                previous = await pending_get
                assert not previous.is_error, previous.structured_content
            for _ in range(35):
                observed = await agent.call_tool(
                    "execution.get",
                    {
                        "operationRef": submitted.structured_content["operation_ref"],
                        "waitMs": 1500,
                    },
                )
                if observed.is_error:
                    error = observed.structured_content.get("error", {})
                    assert (
                        error.get("code") == "REGISTRY_BUSY"
                        and error.get("commitState") == "committed"
                    ), observed.structured_content
                    # The exact accepted PG Job is durable. An
                    # uncertain observation requires read-only
                    # reattachment, NEVER a new effect submission.
                    exact = await caller.call_tool(
                        "runtime.harness", "job.get", {"jobId": late_job}
                    )
                    assert exact["job"]["jobId"] == late_job
                    await asyncio.sleep(0.1)
                    continue
                if observed.structured_content["terminal"]:
                    break
            assert not observed.is_error, observed.structured_content
            assert observed.structured_content["terminal"]
            assert observed.structured_content["exit_code"] != 0
            observed_effect = False
            for artifact_id in observed.structured_content["artifact_ids"]:
                content = await agent.call_tool(
                    "artifact.read",
                    {
                        "operationRef": submitted.structured_content["operation_ref"],
                        "artifactId": artifact_id,
                        "maxBytes": 65_536,
                    },
                )
                assert not content.is_error, content.structured_content
                observed_effect |= late_output in content.structured_content["content"]
            assert not observed_effect, "revoked native receiver must not produce payload effect"
            assert (
                psql(
                    "SELECT count(*) FROM fresh.job_events "
                    f"WHERE job_id='{late_job}' AND event_type='DISPATCH_ISSUED'"
                ).strip()
                == "1"
            ), "source revocation cannot create a second dispatch"
            print("R24_ISSUER_ON_SPAWN_CURRENT_REVOKED_EFFECT_DENIED")
