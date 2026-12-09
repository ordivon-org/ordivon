"""The last permitted Runtime read is evidence, not a request to poll again."""

import json

import pytest

from ordivon_harness import cli, independent_cli
from ordivon_harness.ordivon.model import ScriptedTurnAdapter
from tests.pg_test_support import FakeNativeWorkspaceClaimRegistry
from tests.test_plugin_gateway_effect import (
    FixedClock,
    GatewayExecutionFixture,
    _adapter,
    _contract,
    _factory,
)


@pytest.mark.parametrize("lost_reply", [False, True])
@pytest.mark.parametrize("ready_poll", [1, 19, 20, 21])
def test_cli_consumes_last_poll_without_redispatch(
    ready_poll, lost_reply, pg_schema, tmp_path, monkeypatch, capsys,
):
    # Recovery reads the original job once before entering the bounded polling loop.
    ready_on = ready_poll + int(lost_reply)
    class DelayedGateway(GatewayExecutionFixture):
        reads = 0

        def call_tool(self, name, arguments):
            error, result = super().call_tool(name, arguments)
            if name == "execution.get":
                self.reads += 1
                if self.reads < ready_on:
                    result.update(
                        terminal=False, state="working", delivery_disposition="in_progress",
                        execution_disposition=None, exit_code=None,
                    )
            return error, result

    gateway = DelayedGateway(response_loss=lost_reply)
    contract = _contract(_factory(gateway))
    file = tmp_path / "run.json"
    file.write_text(json.dumps(contract.to_dict()), encoding="utf-8")
    claims = FakeNativeWorkspaceClaimRegistry()
    monkeypatch.setattr(independent_cli, "OfficialMcpClient", lambda *a, **kw: gateway)
    monkeypatch.setattr(independent_cli, "_native_claim_client", lambda *a: claims)
    monkeypatch.setattr(independent_cli, "configured_postgres", lambda: pg_schema)
    monkeypatch.setattr(cli, "_wall_clock_ms", FixedClock())
    first_model = _adapter()
    done = first_model._results[-1]
    adapters = iter((first_model, ScriptedTurnAdapter((done,))))
    monkeypatch.setattr(independent_cli, "_adapter", lambda *a: next(adapters))
    options = [
        "--gateway-url", "https://gateway-mcp.ordivon.com/mcp",
        "--gateway-workspace-id", "ws-plugin-h2", "--gateway-executable", "/usr/bin/rg",
        "--gateway-env-variable", "ORDIVON_TEST", "--gateway-max-timeout-ms", "10000",
        "--gateway-bearer-token-file", str(tmp_path / "unused"),
    ]

    def invoke(*argv):
        cli.main([*argv, *options])
        captured = capsys.readouterr()
        assert not captured.err, captured.err
        return json.loads(captured.out)

    result = invoke("run", str(file), "--message", "Observe the one existing job.")
    assert gateway.reads == min(ready_poll, 20) + int(lost_reply)
    if ready_poll > 20:
        assert result["stopCode"] == "runtime_unknown"
        assert result["run"]["status"] == "paused"
        result = invoke("resume", contract.harness_run_id, "--message", "Read the original job.")
    assert result["stopCode"] == "candidate_completed"
    assert result["run"]["status"] == "completed"
    assert gateway.reads == ready_on
    submits = [args for name, args in gateway.calls if name == "execution.submit"]
    assert len(submits) == 1
    assert all(
        args["requestId"] == submits[0]["requestId"]
        for name, args in gateway.calls if name in ("execution.get", "execution.resolve")
    )
