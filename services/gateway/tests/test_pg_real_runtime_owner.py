"""Opt-in physical Gateway -> PostgreSQL Runtime consumer acceptance.

The provider is a disposable native PostgreSQL cluster and real PG Runtime MCP
binary. This test does not touch any installed Gateway, SQL role, HBA, or secrets.
Invoke with ORDIVON_GATEWAY_PG_E2E_BINARY=/path/to/verified/ordivon-runtime-pg.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import socket
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from mcp import Client
from pg_runtime_owner_cases.execution import (
    verify_contained_profile,
    verify_direct_execution,
)
from pg_runtime_owner_cases.issuer import verify_issuer_contract
from pg_runtime_owner_cases.northbound import verify_northbound

from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.upstream import McpOwnerCaller, OwnerEndpoint


async def verify_issuer_adapter(
    agent: Client, source_root: Path, psql: Callable[..., str], valid_source: dict, actual_job: str
) -> None:
    # Existing Harness Gateway effect adapter must recognize
    # the dedicated physical owner alias and consume the
    # old immutable Job through the real MCP SDK, never
    # creating a second Runtime attempt on recovery.
    # Explicit checked-out Harness source for this
    # optional real-PG consumer; no global wheel fallback.
    import sys

    harness_source_path = str(source_root / "harness/src")
    if harness_source_path not in sys.path:
        sys.path.insert(0, harness_source_path)
    from ordivon_harness.agent_plugin import AgentPluginMcpComponent
    from ordivon_harness.plugin_gateway_effect import (
        GatewayMcpRuntimeAdapter,
        PluginGatewayExecutionGrant,
    )

    loop = asyncio.get_running_loop()

    class RealHarnessSdkPort:
        def call_tool(self, name, arguments):
            result = asyncio.run_coroutine_threadsafe(
                agent.call_tool(name, arguments), loop
            ).result(timeout=35)
            assert isinstance(result.structured_content, dict)
            return result.is_error, result.structured_content

    adapter = GatewayMcpRuntimeAdapter(
        AgentPluginMcpComponent(
            name="r26-authenticated-harness-gateway",
            transport="streamable-http",
            url="https://gateway.local.invalid/mcp",
        ),
        RealHarnessSdkPort(),
        PluginGatewayExecutionGrant(
            capability="execution.harness",
            workspace_id="ws-gateway-native",
            executable_allowlist=("/usr/bin/printf",),
        ),
    )
    historical = await asyncio.to_thread(
        adapter.call_tool,
        "workspace.exec",
        {
            "clientRequestId": valid_source["clientRequestId"],
            "execution": {
                **valid_source["execution"],
                "foreignReferences": valid_source["foreignReferences"],
            },
        },
    )
    assert historical["jobId"] == actual_job
    assert historical["semanticCompletionEvaluated"] is False
    assert (
        psql(
            "SELECT count(*) FROM fresh.job_events "
            f"WHERE job_id='{actual_job}' AND event_type='DISPATCH_ISSUED'"
        ).strip()
        == "1"
    )
    print("R26_REAL_HARNESS_GATEWAY_EFFECT_ADAPTER_REPLAY_NO_REDISPATCH")


async def verify_ordinary_adapter(
    agent: Client,
    psql: Callable[..., str],
    agent_request: str,
    source_manifest: dict,
    native_job_id: str,
    north_ref: str,
) -> None:
    # Consume the ACTUAL typed SDK's Gateway HTTP/Runtime
    # Owner receipts through the *production* Harness
    # adapter. These bytes originate in real PG Job and
    # systemd Runner, not the Harness fake MCP fixture.
    # Reuse the already-committed Job: NO second dispatch.
    from ordivon_harness.agent_plugin import AgentPluginMcpComponent
    from ordivon_harness.plugin_gateway_effect import (
        GatewayMcpRuntimeAdapter,
        PluginGatewayExecutionGrant,
    )

    loop = asyncio.get_running_loop()

    class RealSdkHarnessMcpPort:
        def __init__(self, *, shadow_owner_alias: bool = False):
            self.shadow_owner_alias = shadow_owner_alias

        def call_tool(self, name, arguments):
            # Production Harness port is synchronous; the
            # official MCP Client is async. This *test-only*
            # thread adapter keeps the existing Gateway
            # SDK session and Runtime authority unchanged.
            response = asyncio.run_coroutine_threadsafe(
                agent.call_tool(name, arguments),
                loop,
            ).result(timeout=35)
            assert isinstance(response.structured_content, dict)
            payload = response.structured_content
            if self.shadow_owner_alias and name == "execution.submit":
                # After ACTUAL native SDK response, inject a
                # second contradictory alias. This is an
                # adversarial protocol-consumer boundary,
                # NOT a claim the official Gateway emits it.
                payload = {**payload, "ownerId": "runtime.windows"}
            return response.is_error, payload

    real_component = AgentPluginMcpComponent(
        name="real-pg-gateway-sdk",
        transport="streamable-http",
        url="https://gateway.local.invalid/mcp",
    )
    real_grant = PluginGatewayExecutionGrant(
        capability="execution.linux",
        workspace_id="ws-gateway-native",
        executable_allowlist=("/usr/bin/printf",),
    )
    harness_adapter = GatewayMcpRuntimeAdapter(
        real_component,
        RealSdkHarnessMcpPort(),
        real_grant,
    )
    real_request = {
        "clientRequestId": agent_request,
        "execution": source_manifest["execution"],
    }
    true_owner_submit = await asyncio.to_thread(
        harness_adapter.call_tool,
        "workspace.exec",
        real_request,
    )
    assert true_owner_submit["jobId"] == native_job_id
    true_owner_resolution = await asyncio.to_thread(
        harness_adapter.call_tool,
        "task.list",
        {
            "clientRequestId": agent_request,
            "workspaceId": "ws-gateway-native",
        },
    )
    assert true_owner_resolution["jobs"] == [
        {
            "jobId": native_job_id,
            "clientRequestId": agent_request,
            "workspaceId": "ws-gateway-native",
        }
    ]
    true_owner_observed = await asyncio.to_thread(
        harness_adapter.call_tool,
        "task.observe",
        {"jobId": native_job_id, "waitMs": 0},
    )
    assert true_owner_observed["jobId"] == native_job_id
    assert true_owner_observed["executionTerminal"] is True
    assert true_owner_observed["deliveryDisposition"] == "committed"
    assert true_owner_observed["resultAvailable"] is True
    assert true_owner_observed["semanticCompletionEvaluated"] is False
    assert harness_adapter._operation_refs == {native_job_id: north_ref}
    assert harness_adapter._operation_requests == {native_job_id: agent_request}
    from ordivon_harness.runtime_port import HarnessRuntimeClientError

    adversarial_adapter = GatewayMcpRuntimeAdapter(
        real_component,
        RealSdkHarnessMcpPort(shadow_owner_alias=True),
        real_grant,
    )
    with pytest.raises(HarnessRuntimeClientError, match="conflicting"):
        await asyncio.to_thread(
            adversarial_adapter.call_tool,
            "workspace.exec",
            real_request,
        )
    # Even a genuine Owner reply cannot be bound to
    # an internally contradictory foreign source claim.
    assert adversarial_adapter._operation_refs == {}
    assert adversarial_adapter._operation_requests == {}
    native_dispatch_after_harness_adapter = psql(
        "SELECT count(*) FROM fresh.job_events e JOIN fresh.jobs j "
        "ON e.job_id=j.job_id WHERE e.event_type='DISPATCH_ISSUED' "
        f"AND j.principal='pg-consumer' AND j.client_request_id='{agent_request}'"
    ).strip()
    assert native_dispatch_after_harness_adapter == "1"
    print("R25_ACTUAL_GATEWAY_SDK_TO_HARNESS_RECEIPT_ADAPTER_SAME_NATIVE_PG_JOB_NO_SECOND_DISPATCH")
    print(
        "R25_REAL_NATIVE_SDK_RECEIPT_WITH_INJECTED_CONFLICTING"
        "_OWNER_ALIAS_REJECTED_BEFORE_JOB_BINDING"
    )


@pytest.mark.skipif(
    not os.getenv("ORDIVON_GATEWAY_PG_E2E_BINARY"),
    reason="requires explicit disposable native PostgreSQL/PG Runtime integration opt-in",
)
def test_actual_gateway_to_native_pg_mcp_job_and_artifact() -> None:
    with_owner(wake=False)


@pytest.mark.skipif(
    not os.getenv("ORDIVON_GATEWAY_PG_E2E_BINARY"),
    reason="requires explicit isolated PG18 + Runtime binary",
)
@pytest.mark.parametrize("split_transport", [False, True], ids=["same-schema", "split-schema"])
def test_native_wake_transport(split_transport: bool) -> None:
    with_owner(wake=True, split_transport=split_transport)


@pytest.mark.skipif(
    not (
        os.getenv("ORDIVON_GATEWAY_PG_E2E_BINARY")
        and os.getenv("ORDIVON_GATEWAY_PG_E2E_HOST_PYTHON")
    ),
    reason="requires isolated PG18, Runtime binary and locked Host Python",
)
def test_native_wake_producer() -> None:
    with_owner(wake=True, producer=True)


def with_owner(*, wake: bool, producer: bool = False, split_transport: bool = False) -> None:
    binary = Path(os.environ["ORDIVON_GATEWAY_PG_E2E_BINARY"]).resolve(strict=True)
    assert binary.is_file()
    source_root = Path(__file__).resolve().parents[2]
    schema = source_root / "runtime/crates/ordivon-runtime-core/sql/pg_fresh_epoch.sql"
    assert schema.is_file()
    runner = Path(
        os.getenv(
            "ORDIVON_GATEWAY_PG_E2E_RUNNER", "/usr/local/libexec/ordivon/ordivon-runtime-runner"
        )
    ).resolve(strict=True)
    assert runner.is_file()

    root = Path(tempfile.mkdtemp(prefix="ordivon-gateway-pg-e2e-", dir="/var/tmp"))
    root.chmod(0o700 if wake else 0o777)
    if wake and os.geteuid() == 0:
        os.chown(root, 65534, 65534)
    pg_started = False
    server = None

    def run(
        cmd: list[str], *, unprivileged: bool = False, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        def to_nobody() -> None:
            os.setgroups([])
            os.setgid(65534)
            os.setuid(65534)

        process = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=35,
            env=env,
            preexec_fn=to_nobody if unprivileged and os.geteuid() == 0 else None,
        )
        assert process.returncode == 0, (
            f"physical fixture command {cmd[0]} failed {process.returncode}: "
            f"{process.stderr[-750:]}"
        )
        return process

    def psql(statement: str | None = None, *, sqlfile: Path | None = None) -> str:
        args = [
            "psql",
            "-X",
            "-w",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            str(root),
            "-p",
            "5432",
            "-U",
            "postgres",
            "-d",
            "postgres",
        ]
        if statement is not None:
            args += ["-c", statement]
        if sqlfile is not None:
            args += ["-f", str(sqlfile)]
        env = os.environ.copy()
        env["PGOPTIONS"] = "-c search_path=fresh"
        return run(args, env=env).stdout

    try:
        run(
            [
                "initdb",
                "-A",
                "trust",
                "-U",
                "postgres",
                "--no-locale",
                "--encoding=UTF8",
                "-D",
                str(root / "data"),
            ],
            unprivileged=True,
        )
        run(
            [
                "pg_ctl",
                "-D",
                str(root / "data"),
                "-o",
                f"-k {root} -h '' -p 5432 -c fsync=off",
                "-l",
                str(root / "postgres.log"),
                "-w",
                "start",
            ],
            unprivileged=True,
        )
        pg_started = True

        psql("CREATE SCHEMA fresh")
        psql(sqlfile=schema)
        psql(
            "INSERT INTO fresh._stage_control "
            "VALUES('source','QUALIFIED_WRITER','" + "a" * 64 + "',true)"
        )
        # Mirror the existing Rust pg_vertical native PG fixture: a source
        # seal alone cannot authorize effects after a PITR/timeline fork.
        # This is an isolated operator-owned test cluster, never a live PG.
        physical = psql(
            "SELECT (SELECT system_identifier::text FROM pg_control_system())"
            " || '|' || (SELECT timeline_id FROM pg_control_checkpoint())"
        ).strip()
        system_id, timeline = physical.split("|", 1)
        writer_epoch = hashlib.sha256(
            (
                "ordivon-pg-writer-epoch-v1\0"
                + "a" * 64
                + "\0"
                + system_id
                + "\0"
                + str(int(timeline))
            ).encode("utf-8")
        ).hexdigest()
        psql(
            "INSERT INTO fresh._stage_control "
            f"VALUES('epoch','QUALIFIED_EPOCH','{writer_epoch}',true)"
        )
        psql(
            "CREATE ROLE runtime_app LOGIN; "
            "GRANT USAGE ON SCHEMA fresh TO runtime_app; "
            "GRANT ALL ON ALL TABLES IN SCHEMA fresh TO runtime_app; "
            "REVOKE ALL ON fresh._stage_control FROM runtime_app; "
            "GRANT SELECT, UPDATE(id) ON fresh._stage_control TO runtime_app"
        )
        # Role identity is distinct from the operator (and has no column
        # UPDATE on the source-seal or promotion flags).
        assert (
            "f"
            in psql(
                "SELECT has_column_privilege("
                "'runtime_app','fresh._stage_control',"
                "'promotion_allowed','UPDATE')"
            ).lower()
        )

        repository = root / "source"
        run(["git", "init", "-q", str(repository)])
        run(
            [
                "git",
                "-C",
                str(repository),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "fresh",
            ]
        )

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        token = secrets.token_urlsafe(40)
        tokenfile = root / "runtime-bearer"
        tokenfile.write_text(token)
        tokenfile.chmod(0o600)
        assert stat.S_IMODE(tokenfile.stat().st_mode) == 0o600
        issuer_isolated = os.getenv("ORDIVON_GATEWAY_PG_E2E_ISSUER_ISOLATED") == "1"
        contained_cutover = os.getenv("ORDIVON_GATEWAY_PG_E2E_CONTAINED_ONLY") == "1"
        if contained_cutover:
            # This isolated physical test cannot share the legacy Harness
            # Source-currentness fixture (which requires trusted_local).
            assert not issuer_isolated
            assert os.getenv("ORDIVON_GATEWAY_PG_E2E_ISSUER_ADMISSION") != "1"
            # The invoking native Job exposes CARGO_TARGET_DIR through its
            # own private /run mount. systemd Manager's sibling PG Attempt
            # cannot bind that path, even though this Python process can
            # stat it (226/NAMESPACE). Reuse the original Native PG fixture's
            # host-visible Runner copy, scoped to this disposable PG root.
            host_runner = root / "ordivon-runtime-runner"
            shutil.copy2(runner, host_runner)
            host_runner.chmod(0o755)
            assert (
                hashlib.sha256(host_runner.read_bytes()).digest()
                == hashlib.sha256(runner.read_bytes()).digest()
            )
            runner = host_runner
        if issuer_isolated:
            assert os.getenv("ORDIVON_GATEWAY_PG_E2E_ISSUER_ADMISSION") == "1"
            harness_tokenfile = root / "harness-private-bearer"
            harness_tokenfile.write_text(secrets.token_urlsafe(40))
            harness_tokenfile.chmod(0o600)
        else:
            harness_tokenfile = None

        # Private-test-only launcher barrier, not a replacement Runner.
        # Native Runtime attests the true Runner binary as executionProvider:
        # wrapping Runner itself correctly fails provider-digest checks.
        # The existing Rust Runtime invokes systemd-run AFTER a committed
        # DISPATCH_ISSUED. Gate only the CLI invocation via a private PATH
        # override, then exec the REAL systemd-run with unchanged arguments.
        # The native Runner binary, service Unit and PG evidence remain real.
        dispatch_gate = os.getenv("ORDIVON_GATEWAY_PG_E2E_DISPATCH_GATE") == "1"
        if dispatch_gate:
            assert os.getenv("ORDIVON_GATEWAY_PG_E2E_REAL_HARNESS_SOURCE") == "1", (
                "dispatch gate must use the genuine PG Harness issuer source"
            )
        gate_enabled = root / "r24-gate-enabled"
        gate_ready = root / "r24-before-systemd-run"
        gate_release = root / "r24-systemd-run-release"
        gate_tools = root / "r24-launcher-tools"
        if dispatch_gate:
            import shlex

            gate_tools.mkdir(mode=0o755)
            launcher = gate_tools / "systemd-run"
            launcher.write_text(
                "#!/usr/bin/bash\n"
                "set -euo pipefail\n"
                f"if test -f {shlex.quote(str(gate_enabled))}; then\n"
                f"  printf 'native-dispatch-committed-before-systemd-run\n' "
                f"> {shlex.quote(str(gate_ready))}\n"
                "  for i in $(seq 1 600); do\n"
                f"    if test -e {shlex.quote(str(gate_release))}; then break; fi\n"
                "    sleep 0.05\n"
                "  done\n"
                f"  test -e {shlex.quote(str(gate_release))} || exit 125\n"
                "fi\n"
                'exec /usr/bin/systemd-run "$@"\n'
            )
            launcher.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "ORDIVON_PG_BIND": f"127.0.0.1:{port}",
                "ORDIVON_PG_TOKEN": token,
                "ORDIVON_PG_DSN": f"host={root} user=runtime_app dbname=postgres",
                "ORDIVON_PG_SCHEMA": "fresh",
                "ORDIVON_PG_SOURCE_SHA256": "a" * 64,
                "ORDIVON_PG_STORE_ROOT": str(root / "store"),
                "ORDIVON_PG_RUNNER": str(runner),
                "ORDIVON_PG_EXECUTABLE_ROOTS_JSON": '["/usr/bin","/bin"]',
                "ORDIVON_PG_PRINCIPAL": "pg-consumer",
            }
        )
        if contained_cutover:
            env["ORDIVON_PG_ORDINARY_EXECUTION_PROFILE"] = "contained_local"
            # The native contained-only Runtime requires an operator-owned,
            # non-root task identity even in a disposable PostgreSQL fixture.
            # Use the same isolated nobody identity as the native PG18 tests;
            # never borrow production Runtime or Gateway credentials.
            env["ORDIVON_PG_WORKSPACE_UID"] = "65534"
            env["ORDIVON_PG_WORKSPACE_GID"] = "65534"
        if os.getenv("ORDIVON_GATEWAY_PG_E2E_ISSUER_ADMISSION") == "1":
            # Same cluster and issuer, with either legacy strict whole-endpoint
            # policy or the distinct authenticated Harness route.
            private = root / "issuer-receiver-private"
            private.mkdir(mode=0o700)
            dsn_file = private / "dsn"
            dsn_file.write_text(env["ORDIVON_PG_DSN"], encoding="utf-8")
            dsn_file.chmod(0o600)
            env["ORDIVON_PG_DSN_FILE"] = str(dsn_file)
            env["ORDIVON_PG_HARNESS_ISSUER_SCHEMA"] = "harness_r22_source"
            if issuer_isolated:
                assert harness_tokenfile is not None
                env["ORDIVON_PG_HARNESS_TOKEN_FILE"] = str(harness_tokenfile)
                env["ORDIVON_PG_HARNESS_PRINCIPAL"] = "harness-native-test"
        if dispatch_gate:
            # Only this disposable owner process sees the PATH tool barrier.
            # No installed Runtime, global PATH or native Runner is changed.
            env["PATH"] = str(gate_tools) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
        with (root / "runtime.log").open("wb") as log:
            server = subprocess.Popen([str(binary)], env=env, stdout=log, stderr=log)
        for _ in range(120):
            if server.poll() is not None:
                # An early native process exit is not evidence about Gateway's
                # reference forwarding. Keep the failure attributable while
                # preventing the private loopback bearer from entering logs.
                native_log = (root / "runtime.log").read_text(errors="replace")
                native_log = native_log.replace(token, "[REDACTED_BEARER]")
                pytest.fail(
                    f"fresh PG MCP exited before connection (exit={server.returncode}): "
                    f"{native_log[-1200:]}"
                )
            with socket.socket() as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.05)
        else:
            pytest.fail("fresh PG MCP endpoint did not start")

        # Opt-in cross-owner qualification. It exercises the ACTUAL Harness
        # PG Run/Intent/Fence producer against this SAME disposable PG18
        # cluster and native Gateway->Runtime->Runner; ordinary Gateway
        # tests do not depend on Harness' Python environment or package.
        harness_source = os.getenv("ORDIVON_GATEWAY_PG_E2E_REAL_HARNESS_SOURCE") == "1"
        issuer_bound = os.getenv("ORDIVON_GATEWAY_PG_E2E_ISSUER_ADMISSION") == "1"
        if issuer_bound:
            assert harness_source, "issuer admission opt-in requires real Harness PG source"

        def verified_harness_source(
            stage: str, *, expect_rejection: bool = False, **settings: str
        ) -> dict:
            interpreter = os.environ.get("ORDIVON_GATEWAY_PG_E2E_HARNESS_PYTHON")
            assert interpreter and Path(interpreter).is_file(), (
                "opt-in source test requires an existing qualified Harness Python interpreter"
            )
            script = (
                source_root
                / "harness/rust-migration/consumer-acceptance"
                / {
                    "prepare": "real_pg_fenced_gateway_source.py",
                    "supersede": "real_pg_fenced_gateway_supersede.py",
                    "unknown": "real_pg_fenced_gateway_receipt.py",
                    "reconcile": "real_pg_fenced_gateway_receipt.py",
                }[stage]
            )
            assert script.is_file(), "real Harness source and receipt must exist"
            source_env = {
                **os.environ,
                "PYTHONPATH": str(source_root / "harness/src"),
                "ORDIVON_R22_HARNESS_PG_DSN": (
                    f"host={root} port=5432 dbname=postgres user=postgres"
                ),
                "ORDIVON_R22_RUNTIME_WORKSPACE": "ws-gateway-native",
                "ORDIVON_R22_RECEIPT_STAGE": stage,
                **({"ORDIVON_R25_REAL_EPOCH_ISSUER": "1"} if issuer_bound else {}),
                **settings,
            }
            verified = subprocess.run(
                [interpreter, str(script)],
                env=source_env,
                text=True,
                capture_output=True,
                timeout=35,
                check=False,
            )
            if expect_rejection:
                assert verified.returncode != 0, (
                    "wrong native Owner Job must not settle another Harness Tool Intent"
                )
                assert "OWNER_SOURCE_IDENTITY_MISMATCH" in verified.stderr, (
                    "unrelated source/PG failure cannot masquerade as Owner identity rejection: "
                    f"{verified.stderr[-800:]}"
                )
                return {"rejected": True}
            assert verified.returncode == 0, (
                f"Harness source {stage} failed: {verified.stderr[-1200:]}"
            )
            return json.loads(verified.stdout.strip().splitlines()[-1])

        async def scenario() -> None:
            endpoints = {
                "runtime.linux": OwnerEndpoint(
                    url=f"http://127.0.0.1:{port}/mcp",
                    bearer_token_file=str(tokenfile),
                )
            }
            if issuer_isolated:
                assert harness_tokenfile is not None
                endpoints["runtime.harness"] = OwnerEndpoint(
                    url=f"http://127.0.0.1:{port}/harness/mcp",
                    bearer_token_file=str(harness_tokenfile),
                )
                # The two physical ingress profiles must not share a Bearer:
                # a valid normal credential cannot become a Harness authority.
                import urllib.error
                import urllib.request

                for endpoint, wrong_token in [
                    ("/harness/mcp", token),
                    ("/mcp", harness_tokenfile.read_text()),
                ]:
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{port}{endpoint}",
                        data=b"{}",
                        method="POST",
                        headers={"Authorization": f"Bearer {wrong_token}"},
                    )
                    with pytest.raises(urllib.error.HTTPError) as denied:
                        urllib.request.urlopen(request, timeout=2)
                    assert denied.value.code == 401
            caller = McpOwnerCaller(endpoints)
            gateway = GatewayService(caller)
            # The native Gateway capability discovery must consume PG runtime.describe,
            # not infer provider readiness merely because its route exists.
            discovered = await gateway.capability_describe("execution.linux")
            assert len(discovered.capabilities) == 1
            assert discovered.capabilities[0].capability == "execution.linux"
            assert discovered.capabilities[0].available is True
            workspace = await caller.call_tool(
                "runtime.linux",
                "workspace.open",
                {
                    "workspaceId": "ws-gateway-native",
                    "sourceRepo": str(repository),
                    "sourceRevision": "HEAD",
                },
            )
            assert workspace["workspaceId"] == "ws-gateway-native"
            wake_context = "contained_local" if contained_cutover else "trusted_local"
            if producer:
                from pg_runtime_owner_cases.wake_producer import verify_producer

                await verify_producer(
                    gateway, caller, root, source_root, psql, context=wake_context
                )
                return
            if wake:
                from pg_runtime_owner_cases.wake import verify_wake

                await verify_wake(
                    gateway,
                    root,
                    source_root,
                    psql,
                    context=wake_context,
                    split_transport=split_transport,
                )
                return
            if contained_cutover:
                await verify_contained_profile(gateway, discovered, psql)
                return
            if issuer_isolated:
                projection = await gateway.capability_describe("execution.harness")
                assert projection.capabilities[0].available is True
                ordinary = await gateway.execution_submit(
                    capability="execution.linux",
                    request_id="r26-ordinary-unfenced",
                    workspace_id="ws-gateway-native",
                    executable="/usr/bin/printf",
                    args=["R26_ORDINARY_RUNTIME_NOT_BLOCKED"],
                )
                assert ordinary.owner_id == "runtime.linux"
                for _ in range(30):
                    ordinary_seen = await gateway.execution_get(
                        ordinary.operation_ref, wait_ms=1500
                    )
                    if ordinary_seen.terminal:
                        break
                assert ordinary_seen.terminal and ordinary_seen.exit_code == 0
                print("R26_SAME_PG_DISTINCT_PRINCIPAL_NORMAL_UNFENCED_REAL_JOB_SUCCEEDED")
            if issuer_bound:
                await verify_issuer_contract(
                    gateway,
                    caller,
                    psql,
                    verified_harness_source,
                    issuer_isolated,
                    dispatch_gate,
                    gate_enabled,
                    gate_ready,
                    gate_release,
                    root,
                    source_root,
                    verify_issuer_adapter,
                )
                return
            request_id, receipt = await verify_direct_execution(gateway, caller)
            await verify_northbound(
                gateway,
                caller,
                psql,
                receipt,
                request_id,
                root,
                harness_source,
                issuer_bound,
                dispatch_gate,
                gate_enabled,
                gate_ready,
                gate_release,
                verified_harness_source,
                verify_ordinary_adapter,
            )

        asyncio.run(scenario())
    finally:
        # The native Runner gate is test-only. Never allow failed test cleanup
        # to leave an already-admitted systemd unit hung before real exec.
        if "gate_release" in locals() and dispatch_gate:
            gate_release.touch()
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=6)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=6)
        if pg_started:
            run(
                ["pg_ctl", "-D", str(root / "data"), "-m", "immediate", "-w", "stop"],
                unprivileged=True,
            )
        shutil.rmtree(root)
