"""Source PG consumer: one public CLI Run -> existing Gateway Tool bridge.

This uses a deterministic Gateway fixture (NOT an installed live Gateway)
and a scripted Provider (NOT a paid model); the original PostgreSQL Store,
Tool Intent/Fence/OwnerReceipt, and independent CLI entrypoint are real.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from ordivon_harness.cli import build_parser
from ordivon_harness.mcp_http_client import LoopbackClaimFinalizerEndpoint
from tests.pg_test_support import FakeNativeWorkspaceClaimRegistry
from ordivon_harness import independent_cli
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from ordivon_harness.postgres_store import PostgresHarnessStore
from tests.plugin_gateway_fixtures import (
    GatewayExecutionFixture,
    FixedClock,
    _adapter,
    _contract,
    _factory,
)

GATEWAY = "https://gateway-mcp.ordivon.com/mcp"


def runtime_claim_args() -> list[str]:
    return [
        "--runtime-claim-url", "http://127.0.0.1:18581/harness/mcp",
        "--runtime-claim-bearer-token-file", "/tmp/test-runtime-claim-not-read",
    ]


def _bind_test_claim_and_gateway_clients(monkeypatch, gateway):
    claims = FakeNativeWorkspaceClaimRegistry()
    def select(component, **_kwargs):
        return claims if isinstance(component, LoopbackClaimFinalizerEndpoint) else gateway
    monkeypatch.setattr(independent_cli, "OfficialMcpClient", select)
    return claims


def gateway_args() -> list[str]:
    return [
        "--gateway-url",
        GATEWAY,
        "--gateway-workspace-id",
        "ws-plugin-h2",
        "--gateway-executable",
        "/usr/bin/rg",
        "--gateway-env-variable",
        "ORDIVON_TEST",
        "--gateway-max-timeout-ms",
        "10000",
        "--gateway-bearer-token-file",
        "/tmp/r45-test-fake-credential-not-read",
    ]


def test_gateway_cli_profile_is_existing_tool_surface_and_does_not_open_pg(monkeypatch):
    client = GatewayExecutionFixture()
    expected = _factory(client)
    monkeypatch.setattr(
        independent_cli,
        "OfficialMcpClient",
        lambda *args, **kwargs: client,
        raising=False,
    )
    monkeypatch.setattr(
        independent_cli,
        "configured_postgres",
        lambda: (_ for _ in ()).throw(AssertionError("profile opened PostgreSQL")),
    )
    args = build_parser().parse_args(["gateway-profile", *gateway_args()])
    profile = independent_cli.dispatch(args, clock_ms=FixedClock())
    assert profile["toolCatalogDigest"] == expected.catalog_digest
    assert profile["toolGrantDigest"] == expected.grant_digest
    # DeepSeek/OpenAI Chat Completions function names forbid dots.
    assert profile["modelToolDefinition"]["name"] == "execution_submit"
    assert "bearer" not in json.dumps(profile).lower()


def test_dedicated_gateway_cli_requires_local_authenticated_endpoint_before_discovery(monkeypatch):
    def should_not_connect(*args, **kwargs):
        raise AssertionError("must reject the endpoint before connecting")

    monkeypatch.setattr(independent_cli, "OfficialMcpClient", should_not_connect)
    args = build_parser().parse_args(
        ["gateway-profile", *gateway_args(), "--gateway-capability", "execution.harness"]
    )
    with pytest.raises(ValueError, match="loopback"):
        independent_cli.dispatch(args, clock_ms=FixedClock())


def test_gateway_cli_uses_existing_authenticated_loopback_mcp_without_pg(monkeypatch):
    """Accept only exact first-party loopback; remote HTTP is never authorized."""
    client = GatewayExecutionFixture()
    monkeypatch.setattr(
        independent_cli, "OfficialMcpClient", lambda *args, **kwargs: client,
        raising=False,
    )
    monkeypatch.setattr(
        independent_cli, "configured_postgres",
        lambda: (_ for _ in ()).throw(AssertionError("profile accessed PG")),
    )
    arguments = gateway_args()
    arguments[arguments.index(GATEWAY)] = "http://127.0.0.1:8899/mcp"
    profile = independent_cli.dispatch(
        build_parser().parse_args(["gateway-profile", *arguments]),
        clock_ms=FixedClock(),
    )
    assert profile["modelToolDefinition"]["name"] == "execution_submit"
    assert profile["toolCatalogDigest"].startswith("sha256:")
    assert "http://127.0.0.1:8899/mcp" not in profile.get("proofBoundary", "")
    arguments[arguments.index("http://127.0.0.1:8899/mcp")] = "http://localhost:8899/mcp"
    with pytest.raises((ValueError, Exception)):
        independent_cli.dispatch(
            build_parser().parse_args(["gateway-profile", *arguments]),
            clock_ms=FixedClock(),
        )


def test_gateway_cli_existing_run_retains_owner_tool_receipt_in_original_pg(
    monkeypatch, pg_schema, tmp_path: Path
):
    client = GatewayExecutionFixture()
    factory = _factory(client)
    source = _contract(factory)
    contract_file = tmp_path / "gateway-run.json"
    contract_file.write_text(json.dumps(source.to_dict()), encoding="utf-8")
    monkeypatch.setattr(independent_cli, "configured_postgres", lambda: pg_schema)
    _bind_test_claim_and_gateway_clients(monkeypatch, client)
    monkeypatch.setattr(independent_cli, "_adapter", lambda _contract, _args: _adapter())
    args = build_parser().parse_args(
        [
            "run",
            str(contract_file),
            "--message",
            "Run the admitted tool",
            *(gateway_args() + runtime_claim_args()),
        ]
    )
    result = independent_cli.dispatch(args, clock_ms=FixedClock())
    assert result["stopCode"] == "candidate_completed"
    assert result["run"]["status"] == "completed"
    names = [name for name, _ in client.calls]
    assert names == ["execution.submit", "execution.get", "execution.resolve"]
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, source.harness_run_id)
        tool = continuity.load_current_tool_step()
        assert tool.fence is not None
        assert tool.receipt is not None
        assert tool.receipt.status.value == "observed"
        assert tool.receipt.harness_run_id == source.harness_run_id
        assert tool.receipt.runtime_job_ref == "job-h2"
        assert tool.observation is not None
        assert tool.observation["status"] == "observed"
        assert tool.observation["structuredContent"]["jobId"] == "job-h2"
        assert store.load_run(source.harness_run_id).status.value == "completed"
        store.validate_run_history(source.harness_run_id)


def test_gateway_cli_rejects_incomplete_options_before_run(monkeypatch, tmp_path: Path):
    client = GatewayExecutionFixture()
    factory = _factory(client)
    source = _contract(factory)
    contract_file = tmp_path / "contract.json"
    contract_file.write_text(json.dumps(source.to_dict()), encoding="utf-8")
    args = build_parser().parse_args(
        [
            "run",
            str(contract_file),
            "--message",
            "x",
            "--gateway-url",
            GATEWAY,
        ]
    )
    with pytest.raises(ValueError, match="Gateway|gateway"):
        independent_cli.dispatch(args, clock_ms=FixedClock())


def test_gateway_cli_runs_real_bounded_local_process_after_original_pg_intent(
    monkeypatch,
    pg_schema,
    tmp_path: Path,
):
    # The Gateway MCP service is intentionally a source-shaped test client,
    # NOT the installed live Gateway. Its *process* is real and its receipt
    # is tied to the exact original PG Run/ToolStep; no fake process success
    # is accepted for this focused local business consumer.
    from ordivon_harness.ordivon.model import ScriptedTurnAdapter
    from ordivon_harness.plugin_gateway_effect import PluginGatewayExecutionBridgeFactory

    # Use the actual Python runtime already required by Harness, not a
    # distro-specific ripgrep location absent on some GitHub runners.
    # Keep the model grant, Tool Request, and real executable IDENTICAL.
    import sys

    (tmp_path / "source.txt").write_text("needle was really found here\\n", encoding="utf-8")
    physical_program = (
        "from pathlib import Path; "
        "text = Path('source.txt').read_text(encoding='utf-8'); "
        "assert 'needle' in text; print(text.strip())"
    )

    class LocalPhysicalGateway(GatewayExecutionFixture):
        physical: subprocess.CompletedProcess[str] | None = None
        dispatches = 0
        pre_dispatch_passed = False

        def call_tool(self, name, arguments):
            if name == "execution.submit":
                with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
                    continuity = EventSourcedRunContinuity.open(store, "harness-run:plugin-h2")
                    step = continuity.load_current_tool_step()
                    assert step.fence is not None
                    assert step.receipt is None
                    assert step.intent.runtime_operation == "workspace.exec"
                    assert any(
                        ref.get("type") == "dispatch_fence"
                        and ref.get("digest") == step.fence.digest
                        for ref in arguments["authorityReferences"]
                    )
                    self.pre_dispatch_passed = True
                assert arguments["workspaceId"] == "ws-plugin-h2"
                assert arguments["executable"] == sys.executable
                assert arguments["args"] == ["-c", physical_program]
                self.dispatches += 1
                self.physical = subprocess.run(
                    [arguments["executable"], *arguments["args"]],
                    cwd=tmp_path,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            error, payload = super().call_tool(name, arguments)
            if name == "execution.get":
                assert self.physical is not None
                payload.update(
                    state="succeeded" if self.physical.returncode == 0 else "failed",
                    execution_disposition=(
                        "succeeded" if self.physical.returncode == 0 else "failed"
                    ),
                    exit_code=self.physical.returncode,
                    artifact_count=0,
                    artifact_projection_complete=True,
                )
            return error, payload

    client = LocalPhysicalGateway()
    standard = _factory(client)
    factory = PluginGatewayExecutionBridgeFactory(
        standard.component,
        client,
        replace(standard.execution_grant, executable_allowlist=(sys.executable,)),
    )
    source = _contract(factory)
    first, last = _adapter()._results
    call = first.tool_calls[0]
    physical_adapter = ScriptedTurnAdapter(
        (
            replace(first, tool_calls=(replace(call, arguments={
                "executable": sys.executable,
                "args": ["-c", physical_program],
                "cwdRelative": ".",
                "env": {"ORDIVON_TEST": "1"},
                "timeoutMs": 5000,
            }),)),
            last,
        )
    )
    tool_args = (gateway_args() + runtime_claim_args())
    tool_args[tool_args.index("/usr/bin/rg")] = sys.executable
    contract_file = tmp_path / "source-run.json"
    contract_file.write_text(json.dumps(source.to_dict()), encoding="utf-8")
    monkeypatch.setattr(independent_cli, "configured_postgres", lambda: pg_schema)
    _bind_test_claim_and_gateway_clients(monkeypatch, client)
    monkeypatch.setattr(
        independent_cli,
        "_adapter",
        lambda _contract, _args: physical_adapter,
    )
    cli = build_parser().parse_args(
        [
            "run",
            str(contract_file),
            "--message",
            "Find the source marker",
            *tool_args,
        ]
    )
    result = independent_cli.dispatch(cli, clock_ms=FixedClock())
    # Keep real-process outcomes separate from Harness/Gateway semantic states:
    # if CI differs from a local node, report the physical cause first.
    assert client.physical is not None, {
        "reason": "authorized physical Python file-reader never launched",
        "runStatus": result["run"]["status"],
        "stopCode": result["stopCode"],
        "ownerCalls": [name for name, _ in client.calls],
    }
    assert client.physical.returncode == 0, (
        "real Python file-reader process failed", client.physical.returncode,
        client.physical.stdout[-400:], client.physical.stderr[-400:],
    )
    assert result["stopCode"] == "candidate_completed", {
        "runStatus": result["run"]["status"],
        "ownerCalls": [name for name, _ in client.calls],
        "realExitCode": client.physical.returncode,
        "realStdoutTail": client.physical.stdout[-200:],
        "realStderrTail": client.physical.stderr[-200:],
    }
    assert client.pre_dispatch_passed
    assert client.dispatches == 1
    assert "needle was really found here" in client.physical.stdout
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        history = EventSourcedRunContinuity.open(store, source.harness_run_id)
        step = history.load_current_tool_step()
        assert step.receipt is not None
        assert step.receipt.status.value == "observed"
        assert step.receipt.harness_run_id == source.harness_run_id
        assert step.observation is not None
        assert step.observation["structuredContent"]["executionDisposition"] == "succeeded"
        store.validate_run_history(source.harness_run_id)


def test_gateway_cli_rejects_foreign_tool_grant_before_pg_birth(
    monkeypatch,
    pg_schema,
    tmp_path: Path,
):
    client = GatewayExecutionFixture()
    factory = _factory(client)
    source = replace(
        _contract(factory),
        tool_grant_digest="sha256:" + "f" * 64,
    )
    contract_file = tmp_path / "mismatched-grant.json"
    contract_file.write_text(json.dumps(source.to_dict()), encoding="utf-8")
    monkeypatch.setattr(independent_cli, "configured_postgres", lambda: pg_schema)
    _bind_test_claim_and_gateway_clients(monkeypatch, client)
    args = build_parser().parse_args(
        [
            "run",
            str(contract_file),
            "--message",
            "No source grant",
            *(gateway_args() + runtime_claim_args()),
        ]
    )
    with pytest.raises(ValueError, match="source|Gateway"):
        independent_cli.dispatch(args, clock_ms=FixedClock())
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        with pytest.raises(KeyError):
            store.load_run(source.harness_run_id)
    assert client.calls == []


@pytest.mark.parametrize(
    "capability",
    [
        pytest.param("execution.linux", id="existing-linux"),
        pytest.param("execution.harness", id="dedicated-harness-cutover"),
    ],
)
def test_gateway_cli_resume_after_unknown_owner_response_without_redispatch(
    monkeypatch,
    pg_schema,
    tmp_path: Path,
    capability: str,
):
    # The first live process sends a physical request, loses its reply and
    # cannot reconcile. A *new* CLI invocation must read the one original PG
    # Intent and use execution.resolve/get, never submit the same effect again.
    from ordivon_harness.mcp_http_client import LoopbackMcpEndpoint
    from ordivon_harness.ordivon.model import ScriptedTurnAdapter
    from ordivon_harness.plugin_gateway_effect import PluginGatewayExecutionBridgeFactory

    class LostUntilRestart(GatewayExecutionFixture):
        resolution_offline = True
        unresolved_standing: str | None = None
        admitted_request_id: str | None = None

        def call_tool(self, name, arguments):
            assert arguments["capability"] == capability, "must not change the frozen owner route"
            if name == "execution.submit":
                assert self.admitted_request_id is None, "must not submit twice"
                self.admitted_request_id = arguments["requestId"]
                if capability == "execution.harness":
                    import re

                    assert re.fullmatch(r"request:harness:[0-9a-f]{32}", self.admitted_request_id)
                    assert arguments["env"] == {}
                else:
                    assert self.admitted_request_id.startswith("request:harness-gateway:")
            else:
                assert arguments["requestId"] == self.admitted_request_id
            if name == "execution.resolve" and self.resolution_offline:
                self.calls.append((name, dict(arguments)))
                raise ConnectionError("owner reconciliation temporarily unreachable")
            error, payload = super().call_tool(name, arguments)
            if name == "execution.resolve" and self.unresolved_standing is not None:
                payload = {
                    **payload,
                    "resolution": self.unresolved_standing,
                    "operation_ref": None,
                    "native_id": None,
                    "workspace_id": None,
                }
            return error, {**payload, "capability": capability, "owner_id": owner}

    owner = "runtime." + capability.removeprefix("execution.")
    client = LostUntilRestart(response_loss=True)
    client.operation_ref = f"ordivon-exec:v1:{owner}:{client.native_id}"
    ordinary = _factory(client)
    options = (gateway_args() + runtime_claim_args())
    component = ordinary.component
    if capability == "execution.harness":
        endpoint = "http://127.0.0.1:8899/mcp"
        options[options.index(GATEWAY)] = endpoint
        options += ["--gateway-capability", capability]
        component = LoopbackMcpEndpoint(endpoint, name="ordivon-gateway")
    factory = PluginGatewayExecutionBridgeFactory(
        component,
        client,
        replace(ordinary.execution_grant, capability=capability),
    )
    source = _contract(factory)
    contract_file = tmp_path / "source-resume.json"
    contract_file.write_text(json.dumps(source.to_dict()), encoding="utf-8")
    monkeypatch.setattr(independent_cli, "configured_postgres", lambda: pg_schema)
    _bind_test_claim_and_gateway_clients(monkeypatch, client)
    adapter_calls = {"value": 0}

    def scripted_provider(contract, args):
        adapter_calls["value"] += 1
        # After the source UNKNOWN is reconciled, the Caller supplies a fresh
        # Adapter capable of concluding from Owner evidence. Never blind retry.
        first_turn, last_turn = _adapter()._results
        if capability == "execution.harness":
            call = first_turn.tool_calls[0]
            args = {name: value for name, value in call.arguments.items() if name != "env"}
            first_turn = replace(first_turn, tool_calls=(replace(call, arguments=args),))
        return ScriptedTurnAdapter((first_turn, last_turn) if adapter_calls["value"] == 1 else (last_turn,))

    monkeypatch.setattr(independent_cli, "_adapter", scripted_provider)
    clock = FixedClock()
    first = build_parser().parse_args(
        [
            "run",
            str(contract_file),
            "--message",
            "Try the tool once",
            *options,
        ]
    )
    stopped = independent_cli.dispatch(first, clock_ms=clock)
    assert stopped["stopCode"] == "runtime_unknown"
    assert stopped["run"]["status"] == "paused"
    assert [name for name, _ in client.calls] == [
        "execution.submit",
        "execution.resolve",
    ]
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        step = EventSourcedRunContinuity.open(
            store,
            source.harness_run_id,
        ).load_current_tool_step()
        assert step.receipt is not None
        assert step.receipt.status.value == "unknown"
        assert step.intent.client_request_id == client.admitted_request_id
        snapshot = EventSourcedRunContinuity.open(
            store, source.harness_run_id
        ).load_current_snapshot()
        assert snapshot.snapshot.pause_reason.value == "effect-dispatch-pending"
        assert snapshot.snapshot.active_tool_step_intent_digests == (step.intent.digest,)
        original_intent = step.intent.digest
        store.validate_run_history(source.harness_run_id)

    if capability == "execution.harness":
        # Same endpoint, but changing routes must not reconcile or send any
        # physical effect from the existing durable Run under another grant.
        previous = list(client.calls)
        wrong = build_parser().parse_args(
            ["resume", source.harness_run_id, *options[:-2]]
        )
        with pytest.raises(ValueError, match="grant differs"):
            independent_cli.dispatch(wrong, clock_ms=clock)
        assert client.calls == previous

    # ToolUnknownRecoveryR1's paused stutter: a failed observation cannot
    # create another Owner effect or replace the durable intent. Reopen the
    # actual PG Run for each different missing-evidence condition.
    for standing in ("offline", "ambiguous", "absent"):
        client.resolution_offline = standing == "offline"
        client.unresolved_standing = None if client.resolution_offline else standing
        previous = len(client.calls)
        paused = independent_cli.dispatch(
            build_parser().parse_args(["resume", source.harness_run_id, *options]),
            clock_ms=clock,
        )
        assert paused["stopCode"] == "runtime_unknown"
        assert paused["run"]["status"] == "paused"
        new_calls = client.calls[previous:]
        assert new_calls and all(name == "execution.resolve" for name, _ in new_calls)
        assert all(args["requestId"] == client.admitted_request_id for _, args in new_calls)
        with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
            continuity = EventSourcedRunContinuity.open(store, source.harness_run_id)
            step = continuity.load_current_tool_step()
            assert step.intent.digest == original_intent
            assert step.receipt is not None and step.receipt.status.value == "unknown"
            snapshot = continuity.load_current_snapshot().snapshot
            assert snapshot.pause_reason.value == "effect-dispatch-pending"
            assert snapshot.active_tool_step_intent_digests == (original_intent,)
            store.validate_run_history(source.harness_run_id)

    client.resolution_offline = False
    client.unresolved_standing = None
    second = build_parser().parse_args(
        [
            "resume",
            source.harness_run_id,
            "--message",
            "Use existing Owner outcome",
            *options,
        ]
    )
    recovered = independent_cli.dispatch(second, clock_ms=clock)
    assert recovered["stopCode"] == "candidate_completed"
    assert recovered["run"]["status"] == "completed"
    names = [name for name, _ in client.calls]
    assert names.count("execution.submit") == 1
    assert names.count("execution.resolve") >= 2
    assert "execution.get" in names
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, source.harness_run_id)
        step = continuity.load_current_tool_step()
        assert step.receipt is not None
        assert step.receipt.status.value == "observed"
        assert step.receipt.reconciled is True
        assert step.receipt.runtime_job_ref == client.native_id
        assert step.intent.digest == original_intent
        store.validate_run_history(source.harness_run_id)


@pytest.mark.node_qualification
@pytest.mark.skipif(
    __import__("os").environ.get("HARNESS_REAL_GATEWAY_TOOL_TEST") != "1",
    reason="explicit billable Provider + installed Gateway/Runtime acceptance only",
)
def test_live_deepseek_gateway_tool_one_original_pg_run(pg_schema, monkeypatch, tmp_path: Path):
    """Real DeepSeek -> public CLI -> installed Gateway -> native Job -> original PG ToolStep.

    The test node selects an already authorized Workspace, Gateway address and
    private bearer file; no fixture grants execution, mints credentials or
    substitutes a Scripted Provider/Gateway response.
    """
    import os
    import sys
    import time
    import uuid

    from anc_canonical import canonical_digest
    from ordivon_harness.core_contracts import (
        HarnessBoundReference, HarnessPrivacyPolicy, HarnessRunContract,
    )
    from ordivon_harness.mcp_http_client import LoopbackMcpEndpoint, OfficialMcpClient
    from ordivon_harness.ordivon.deepseek import DeepSeekSettings, DeepSeekTurnAdapter

    url = os.environ["HARNESS_REAL_GATEWAY_URL"]
    workspace_id = os.environ["HARNESS_REAL_GATEWAY_WORKSPACE_ID"]
    token_file = os.environ["HARNESS_REAL_GATEWAY_BEARER_TOKEN_FILE"]
    secret = os.environ.get("HARNESS_REAL_DEEPSEEK_SECRET_FILE")
    settings = (
        DeepSeekSettings.from_secret_file(secret)
        if secret else DeepSeekSettings.from_secret_file()
    )
    monkeypatch.setenv("HARNESS_PG_DSN", pg_schema[0])
    monkeypatch.setenv("HARNESS_PG_SCHEMA", pg_schema[1])
    gateway = [
        "--gateway-url", url,
        "--gateway-bearer-token-file", token_file,
        "--gateway-workspace-id", workspace_id,
        "--gateway-executable", "/usr/bin/python3",
        "--gateway-max-timeout-ms", "120000",
    ]

    def cli(*arguments: str) -> dict[str, object]:
        result = subprocess.run(
            [sys.executable, "-m", "ordivon_harness.cli", *arguments],
            capture_output=True, text=True, timeout=230,
            check=False,
        )
        assert result.returncode == 0, result.stderr[-1200:]
        value = json.loads(result.stdout)
        assert value["ok"]
        return value

    profile = cli("gateway-profile", *gateway)
    assert profile["modelToolDefinition"]["name"] == "execution_submit"
    run_id = "harness-run:live-owner-" + uuid.uuid4().hex[:16]

    def ref(kind: str) -> HarnessBoundReference:
        return HarnessBoundReference(
            f"{kind}:r46-live-owner", kind,
            canonical_digest({"liveGatewayTest": kind}),
        )

    contract = HarnessRunContract(
        harness_run_id=run_id,
        harness_implementation_id="ordivon-harness@live-owner-acceptance",
        caller_id="caller:live-gateway-acceptance",
        caller_run_ref="trial:one-real-model-tool",
        objective_ref=ref("objective"),
        context_refs=(ref("context"),),
        provider_id="provider:deepseek",
        adapter_id=DeepSeekTurnAdapter.adapter_id,
        requested_model_id=settings.model,
        tool_catalog_digest=profile["toolCatalogDigest"],
        tool_grant_digest=profile["toolGrantDigest"],
        budget={
            "maxModelCalls": 3, "maxToolCalls": 1,
            "maxObservationBytes": 65536, "maxWallTimeMs": 200000,
            "maxTotalTokens": 18000, "maxModelRetries": 0,
            "maxToolCorrections": 1, "maxConclusionCorrections": 1,
            "maxObservationOnlyTurns": 2, "maxNoProgressTurns": 2,
        },
        completion_contract={"mode": "record"},
        system_manifest_ref=ref("system-manifest"),
        created_at_ms=int(time.time() * 1000),
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=True,
        ),
    )
    source = tmp_path / "contract.json"
    source.write_text(json.dumps(contract.to_dict()), encoding="utf-8")
    prompt = (
        "必须先调用已授权的 execution_submit 工具一次，指定 "
        "executable=/usr/bin/python3，args=[\"-c\", "
        "\"print('ORDIVON_LIVE_HARNESS_GATEWAY_TOOL_OK')\"]，"
        "cwdRelative='.'，timeoutMs=45000；等待工具结果，再提交结论。"
    )
    owner = [
        "--runtime-claim-url", os.environ["HARNESS_REAL_RUNTIME_CLAIM_URL"],
        "--runtime-claim-bearer-token-file", os.environ["HARNESS_REAL_RUNTIME_CLAIM_BEARER_TOKEN_FILE"],
    ]
    requested = ["run", str(source), "--message", prompt, *gateway, *owner]
    if secret:
        # argparse requires global options before the subcommand.
        requested = ["--deepseek-secret", secret, *requested]
    result = cli(*requested)
    assert result["stopCode"] == "candidate_completed"
    assert result["run"]["status"] == "completed"
    assert result["usage"]["modelCalls"] >= 2
    assert result["usage"]["toolCalls"] == 1
    assert result["runReceipt"] is not None
    assert result["completionProposal"] is not None
    assert cli("status", run_id)["run"]["status"] == "completed"
    assert cli("inspect", run_id)["run"]["status"] == "completed"

    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, run_id)
        step = continuity.load_current_tool_step()
        assert step.fence is not None
        assert step.receipt is not None and step.receipt.status.value == "observed"
        assert step.receipt.harness_run_id == run_id
        assert step.observation is not None
        assert step.observation["structuredContent"]["executionDisposition"] == "succeeded"
        job_id = step.receipt.runtime_job_ref
        request_id = step.intent.client_request_id
        assert job_id is not None
        store.validate_run_history(run_id)

    # Observe the real Owner through the same authenticated Gateway, not a
    # second trust layer. This check is separate from model self-report.
    if url.startswith("http://"):
        endpoint = LoopbackMcpEndpoint(url)
    else:
        from ordivon_harness.agent_plugin import AgentPluginMcpComponent
        endpoint = AgentPluginMcpComponent(
            name="ordivon-gateway", transport="streamable-http", url=url
        )
    client = OfficialMcpClient(endpoint, bearer_token_file=Path(token_file))
    error, owner = client.call_tool("execution.get", {
        "operationRef": f"ordivon-exec:v1:runtime.linux:{job_id}",
        "requestId": request_id,
        "capability": "execution.linux",
        "eventLimit": 10,
        "waitMs": 0,
    })
    assert error is False
    assert owner["native_id"] == job_id
    assert owner["terminal"] is True
    assert owner["execution_disposition"] == "succeeded"
    assert owner["delivery_disposition"] == "committed"
    assert owner["exit_code"] == 0
