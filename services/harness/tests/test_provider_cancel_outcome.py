"""A stop signal and the Provider's final reply are independent observations."""

import pytest

from ordivon_harness.agent_run import HarnessAgentRun
from ordivon_harness.ordivon.control import CancellationToken
from ordivon_harness.ordivon.model import ScriptedTurnAdapter
from ordivon_harness.ordivon.run_store_port import HarnessProviderCallRecoveryRequired
from ordivon_harness.postgres_store import PostgresHarnessStore
from tests.test_r3_supported_agent_run import FixedClock, completed, contract


@pytest.mark.parametrize("cancel_ack_lost", [False, True])
@pytest.mark.parametrize(("signal", "last_read", "expected"), [
    ("cancel", "result", "cancelled"),
    ("cancel", "pending", "needs_recovery"),
    ("cancel", "io_error", "needs_recovery"),
    ("deadline", "result", "budget_exhausted"),
    ("deadline", "pending", "needs_recovery"),
    ("deadline", "io_error", "needs_recovery"),
])
def test_interrupted_provider_handle(
    pg_schema, signal, last_read, expected, cancel_ack_lost,
):
    clock, mono = FixedClock(), FixedClock()
    cancellation = CancellationToken(monotonic_ms=mono)
    operations = []
    reply = completed()

    class Handle:
        def cancel(self):
            operations.append("cancel")
            if cancel_ack_lost:
                raise OSError("connection closed before cancellation acknowledgement")

        def poll(self, _timeout):
            operations.append("read")
            if last_read == "io_error":
                raise OSError("last read disconnected")
            return reply if last_read == "result" else None

    class Adapter(ScriptedTurnAdapter):
        def start_invoke(self, _request, _control):
            operations.append("submit")
            if signal == "cancel":
                cancellation.cancel()
            else:
                mono.value += 10_001
            return Handle()

    run = HarnessAgentRun.create(
        *pg_schema, contract("stop-signal"), lambda _: Adapter((reply,)),
        clock_ms=clock, monotonic_ms=mono,
    )
    def invoke():
        return run.run(({"role": "user", "content": "Start."},), cancellation=cancellation)

    if expected == "needs_recovery":
        with pytest.raises(HarnessProviderCallRecoveryRequired):
            invoke()
    else:
        result = invoke().loop_result
        assert result.stop_code.value == expected
        assert result.conclusion is None
        assert result.tool_calls == result.usage["modelRetries"] == 0
        assert result.model_calls == 1 and result.usage["totalTokens"] == 2
        assert run.inspect_terminal().receipt.usage["providerUsage"] == result.usage["providerUsage"]
    assert operations == ["submit", "cancel", "read"]
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        store.validate_run_history(run.harness_run_id)
        events = store.list_run_events(run.harness_run_id)
        status = "completed" if last_read == "result" else "unknown"
        resolved = [e for e in events if e.event_kind == "harness.provider-call-" + status]
        assert len(resolved) == 1
        record = store.get_object(
            resolved[0].data["providerCallRecordObjectDigest"],
            expected_kind="harness-provider-call-record",
        )
        assert record["status"] == status
        assert record["resultDigest"] == (reply.digest if last_read == "result" else None)
        assert sum(e.event_kind == "harness.provider-call-dispatching" for e in events) == 1
