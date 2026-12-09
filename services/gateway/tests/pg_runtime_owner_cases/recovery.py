"""Native receipt reconciliation and exact replay after source revocation."""

from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from mcp import Client

from ordivon_gateway.contracts import ExecutionReceipt
from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.upstream import OwnerCallError


async def verify_harness_reconciliation(
    agent: Client,
    agent_request: str,
    committed_after_terminal: dict,
    got,
    harness_refs: list,
    issuer_bound: bool,
    native_job_id: str,
    north_ref: str,
    psql: Callable[..., str],
    receipt: ExecutionReceipt,
    root: Path,
    source_manifest: dict,
    verified_harness_source: Callable[..., dict],
    verify_ordinary_adapter: Callable[..., Awaitable[None]],
) -> dict:
    source_execution = source_manifest["execution"]
    # Source's original full workspace.exec request is
    # SHA-bound by its ToolIntent. Gateway's public
    # execution.submit does not expose stdout/stderr output
    # ceilings, so the real Runtime Plan may silently use
    # wider default values. A Job/ForeignReference match
    # proves provenance, NOT exact original physical plan.
    assert committed_after_terminal["workspaceId"] == (source_execution["workspaceId"])
    assert Path(committed_after_terminal["executable"]) == Path(
        source_execution["executable"]
    ).resolve(strict=True)
    assert committed_after_terminal["args"] == source_execution["args"]
    assert committed_after_terminal["timeoutMs"] == source_execution["timeoutMs"]
    # Issuer-free correlation does not authenticate the
    # original Harness intent. Runtime legitimately adds only
    # its known Workspace-private defaults to the frozen Plan.
    # A same-PG qualified issuer instead binds the exact
    # original environment: no synthesized defaults allowed.
    # setdefault preserves every explicitly authored value.
    expected_effective_env = dict(source_execution["env"])
    if not issuer_bound:
        expected_effective_env.setdefault("CARGO_TARGET_DIR", "/run/ordivon/cargo-target")
        # The trusted ordinary Runtime owns a shared package download cache,
        # distinct from Workspace-private generated outputs. Fenced requests
        # must still preserve the exact submitted environment.
        expected_effective_env.setdefault(
            "UV_CACHE_DIR", str(root / "store" / "cache" / "shared" / "uv")
        )
        workspace_cache = root / "store" / "cache" / "workspaces" / "ws-gateway-native"
        for name, path in (
            ("XDG_CACHE_HOME", workspace_cache),
            ("PYTHONPYCACHEPREFIX", workspace_cache / "python-bytecode"),
            ("RUFF_CACHE_DIR", workspace_cache / "ruff"),
        ):
            expected_effective_env.setdefault(name, str(path))
    assert committed_after_terminal["env"] == expected_effective_env
    # Runtime's source-faithful normalized Plan stores the
    # *resolved* absolute workspace cwd, not the caller's
    # literal cwdRelative input.
    assert Path(committed_after_terminal["cwd"]) == (
        Path(committed_after_terminal["workspacePath"]) / source_execution["cwdRelative"]
    ).resolve(strict=True)
    source_stdout = source_execution["stdoutLimitBytes"]
    source_stderr = source_execution["stderrLimitBytes"]
    runtime_stdout = committed_after_terminal["stdoutLimitBytes"]
    runtime_stderr = committed_after_terminal["stderrLimitBytes"]
    assert source_stdout == source_stderr == 262144
    assert runtime_stdout > 0 and runtime_stderr > 0
    assert (runtime_stdout, runtime_stderr) == (
        source_stdout,
        source_stderr,
    ), (
        "R22_RED: actual native Runtime Plan output limits differ from "
        "durably committed Harness original Tool Intent; "
        f"source={(source_stdout, source_stderr)}, "
        f"owner={(runtime_stdout, runtime_stderr)}"
    )

    if os.getenv("ORDIVON_GATEWAY_PG_E2E_HARNESS_ADAPTER") == "1":
        await verify_ordinary_adapter(
            agent, psql, agent_request, source_manifest, native_job_id, north_ref
        )
    # Deliberately discard the original submit response as the
    # Harness observation. Source already wrote UNKNOWN; the
    # ONLY recovery input is the true Owner's resolved Job,
    # terminal receipt and same native PG frozen Plan.
    owner_obs = {
        "jobId": native_job_id,
        "clientRequestId": agent_request,
        "executionTerminal": got.structured_content["terminal"],
        "deliveryDisposition": got.structured_content["delivery_disposition"],
        "exitCode": got.structured_content["exit_code"],
    }
    # A different genuine PG Job in the same principal and
    # Workspace is STILL not the Owner receipt for this Intent.
    # No receipt is written for a forged clientRequestId/Job.
    wrong_job = verified_harness_source(
        "reconcile",
        expect_rejection=True,
        ORDIVON_R22_EXPECT_RUN=source_manifest["runId"],
        ORDIVON_R22_EXPECT_REQUEST=agent_request,
        ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(harness_refs),
        ORDIVON_R22_OWNER_JOB=receipt.native_id,
        ORDIVON_R22_OWNER_OBSERVATION=json.dumps(
            {
                **owner_obs,
                "jobId": receipt.native_id,
            }
        ),
    )
    assert wrong_job["rejected"] is True
    print("R22_WRONG_REAL_OWNER_JOB_FAIL_CLOSED_BEFORE_RECEIPT")
    settled = verified_harness_source(
        "reconcile",
        ORDIVON_R22_EXPECT_RUN=source_manifest["runId"],
        ORDIVON_R22_EXPECT_REQUEST=agent_request,
        ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(harness_refs),
        ORDIVON_R22_OWNER_JOB=native_job_id,
        ORDIVON_R22_OWNER_OBSERVATION=json.dumps(owner_obs),
    )
    assert settled["standing"] == "OWNER_CONFIRMED_RECEIPT"
    assert settled["jobId"] == native_job_id
    assert settled["dispatchCount"] == 1
    assert settled["semanticCompletionEvaluated"] is False
    print("R22_TRUE_PG_OWNER_JOB_HARNESS_UNKNOWN_RECONCILED_NO_REDISPATCH")
    return settled


async def verify_post_revoke_replay(
    agent: Client,
    agent_output: str,
    agent_request: str,
    committed_after_terminal: dict,
    gateway: GatewayService,
    harness_refs: list,
    north_ref: str,
    psql: Callable[..., str],
    settled: dict,
    source_manifest: dict,
    source_owner_params: dict,
    verified_harness_source: Callable[..., dict],
) -> None:
    # Three temporally distinct facts:
    # 1) this exact native Owner Job *was* admitted and run,
    # 2) issuer's current Run revision has since superseded
    #    the original Fence, so NEW work needs fresh authority,
    # 3) an exact replay of the already committed request must
    #    resolve historical Job identity without redispatch.
    superseded_history = verified_harness_source(
        "supersede",
        ORDIVON_R24_POST_RECEIPT_REVOKE="1",
        ORDIVON_R22_EXPECT_RUN=source_manifest["runId"],
        ORDIVON_R22_EXPECT_REQUEST=agent_request,
        ORDIVON_R22_EXPECT_REFS_JSON=json.dumps(harness_refs),
    )
    assert superseded_history["standing"] == ("FENCE_SUPERSEDED_BY_DURABLE_RUN_REVISION")
    assert superseded_history["currentRevision"] > (superseded_history["preparedRevision"])
    assert superseded_history["historicalReceiptDigest"] == (settled["receiptDigest"])
    reissued = await agent.call_tool(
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
    assert not reissued.is_error, reissued.structured_content
    assert reissued.structured_content["operation_ref"] == north_ref
    # After revocation, a changed physical intent under the
    # original RequestId must NOT fall back to a fresh Job or
    # silently rewrite immutable historical effect identity.
    with pytest.raises(OwnerCallError) as changed_after_revoke:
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
    assert changed_after_revoke.value.error is not None
    assert changed_after_revoke.value.error["code"] == "IDEMPOTENCY_CONFLICT"
    # Verify through native Owner state, not just SDK reply.
    existing_owner_history = psql(
        "SELECT COUNT(*) FROM fresh.jobs "
        f"WHERE principal='pg-consumer' AND client_request_id='{agent_request}'"
    ).strip()
    assert existing_owner_history == "1"
    dispatches_after_revoke = psql(
        "SELECT count(*) FROM fresh.job_events e JOIN fresh.jobs j "
        "ON e.job_id=j.job_id WHERE e.event_type='DISPATCH_ISSUED' "
        f"AND j.principal='pg-consumer' AND j.client_request_id='{agent_request}'"
    ).strip()
    assert dispatches_after_revoke == "1"
    # Full immutable request identity remains bound to the
    # original frozen Owner Plan even though issuer now rejects
    # that Fence for any future fresh admission.
    assert (
        json.loads(
            psql(
                "SELECT execution_plan_json FROM fresh.jobs "
                f"WHERE principal='pg-consumer' AND client_request_id='{agent_request}'"
            ).strip()
        )
        == committed_after_terminal
    )
    print(
        "R24_POST_ISSUER_REVOCATION_EXACT_REPLAY_SAME_"
        "PG_JOB_NO_NEW_DISPATCH_HISTORICAL_RECEIPT_STABLE"
    )
