from __future__ import annotations

from dataclasses import replace
import hashlib

import pytest

from ordivon_harness import gateway_execution_port as execution_port

from ordivon_harness.gateway_execution_port import (
    GatewayExecutionAmbiguous,
    GatewayExecutionError,
    GatewayExecutionPort,
    GatewayExecutionRequest,
    GatewayExecutionRejected,
)
from ordivon_harness.mcp_http_client import McpToolResponseLost


class FakeGateway:
    def __init__(self, *, lose_submit: bool = False, resolve_state: str = 'found', working_observations: int = 0):
        self.lose_submit = lose_submit
        self.resolve_state = resolve_state
        self.calls: list[tuple[str, dict]] = []
        self.working_observations = working_observations

    def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name == 'execution.submit':
            if self.lose_submit:
                self.lose_submit = False
                raise McpToolResponseLost('response lost after admission')
            return False, {
                'operation_ref': 'ordivon-exec:v1:runtime.windows:job-1',
                'native_id': 'job-1',
                'state': 'working',
                'terminal': False,
            }
        if name == 'execution.resolve':
            if self.resolve_state != 'found':
                return False, {
                    'resolution': self.resolve_state,
                    'request_id': arguments['requestId'],
                    'capability': arguments['capability'],
                }
            return False, {
                'resolution': 'found',
                'request_id': arguments['requestId'],
                'capability': arguments['capability'],
                'workspace_id': request().workspace_id,
                'operation_ref': 'ordivon-exec:v1:runtime.windows:job-1',
                'native_id': 'job-1',
            }
        if name == 'execution.get':
            if self.working_observations > 0:
                self.working_observations -= 1
                return False, {
                    'operation_ref': arguments['operationRef'],
                    'native_id': 'job-1',
                    'state': 'working',
                    'terminal': False,
                }
            return False, {
                'operation_ref': arguments['operationRef'],
                'native_id': 'job-1',
                'state': 'succeeded',
                'terminal': True,
                'delivery_disposition': 'committed',
                'execution_disposition': 'succeeded',
                'exit_code': 0,
                'recovery_required': False,
                'artifacts_available': True,
                'artifact_ids': ['attempt-1.stdout', 'attempt-1.result'],
                'artifact_projection_complete': True,
            }
        if name == 'artifact.read':
            assert arguments['artifactId'] == 'attempt-1.stdout'
            return False, {
                'operation_ref': arguments['operationRef'],
                'owner_id': 'runtime.windows',
                'native_id': 'job-1',
                'artifact_id': 'attempt-1.stdout',
                'digest': 'sha256:' + hashlib.sha256(b'{"standing":"bound"}\n').hexdigest(),
                'offset': 0,
                'content': '{"standing":"bound"}\n',
                'next_offset': 21,
                'eof': True,
            }
        raise AssertionError(name)


def request():
    return GatewayExecutionRequest(
        capability='execution.windows',
        request_id='user-browser:effect-1',
        workspace_id='ws-user-browser-prod',
        executable=r'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
        args=('-NoProfile', '-NonInteractive', '-File', r'C:\\ProgramData\\Ordivon\\chat.ps1'),
        cwd_relative='.',
        context='active_user',
        timeout_ms=60_000,
    )


def test_response_loss_resolves_existing_job_without_second_submit():
    client = FakeGateway(lose_submit=True)
    port = GatewayExecutionPort(client)
    result = port.execute(request())
    assert result.submission_source == 'resolved_after_timeout'
    assert result.native_id == 'job-1'
    assert result.exit_code == 0
    assert [name for name, _ in client.calls] == [
        'execution.submit', 'execution.resolve', 'execution.get'
    ]


def test_stdout_is_read_by_exact_artifact_identity():
    client = FakeGateway()
    port = GatewayExecutionPort(client)
    result = port.execute(request())
    assert result.submission_source == 'receipt'
    assert port.read_stdout(result) == '{"standing":"bound"}\n'
    assert [name for name, _ in client.calls][-1] == 'artifact.read'
    calls = {name: arguments for name, arguments in client.calls if name in ('execution.get', 'artifact.read')}
    assert calls['execution.get']['requestId'] == request().request_id
    assert calls['execution.get']['capability'] == request().capability
    assert calls['artifact.read']['requestId'] == request().request_id
    assert calls['artifact.read']['capability'] == request().capability


@pytest.mark.parametrize("max_bytes", (True, 0, 1_048_577))
def test_stdout_rejects_invalid_page_budget_before_read(max_bytes):
    client = FakeGateway()
    port = GatewayExecutionPort(client)
    result = port.execute(request())
    with pytest.raises(GatewayExecutionError, match="maxBytes"):
        port.read_stdout(result, max_bytes=max_bytes)
    assert not any(name == "artifact.read" for name, _ in client.calls)


@pytest.mark.parametrize(
    "mutation",
    [
        {"capability": "execution.linux"},
        {"native_id": "job-2"},
        {"operation_ref": "ordivon-exec:v1:runtime.windows:job-2"},
    ],
)
def test_stdout_rejects_conflicting_result_binding_before_read(mutation):
    client = FakeGateway()
    port = GatewayExecutionPort(client)
    result = replace(port.execute(request()), **mutation)
    with pytest.raises(GatewayExecutionError, match="operation"):
        port.read_stdout(result)
    assert not any(name == "artifact.read" for name, _ in client.calls)


def test_stdout_rejects_oversized_page_even_at_eof():
    port = GatewayExecutionPort(FakeGateway())
    with pytest.raises(GatewayExecutionError, match="maxBytes"):
        port.read_stdout(port.execute(request()), max_bytes=20)


@pytest.mark.parametrize(
    ("pages", "bad_first_digest"),
    [
        (("甲", "😀"), False),
        (("",), False),
        (("甲", ""), False),
        (("甲", "😀"), True),
    ],
)
def test_stdout_camel_case_utf8_pages_share_one_whole_artifact_digest(pages, bad_first_digest):
    expected = "".join(pages)
    digest = "sha256:" + hashlib.sha256(expected.encode()).hexdigest()

    class PagedGateway(FakeGateway):
        def call_tool(self, name, arguments):
            if name != "artifact.read":
                return super().call_tool(name, arguments)
            index = sum(tool == name for tool, _ in self.calls)
            self.calls.append((name, dict(arguments)))
            offset = len("".join(pages[:index]).encode())
            assert arguments["offset"] == offset
            assert arguments["maxBytes"] == 4
            return False, {
                "operationRef": arguments["operationRef"],
                "nativeId": "job-1",
                "ownerId": "runtime.windows",
                "artifactId": arguments["artifactId"],
                "offset": offset,
                "nextOffset": offset + len(pages[index].encode()),
                "content": pages[index],
                "digest": "sha256:" + "0" * 64 if bad_first_digest and index == 0 else digest,
                "eof": index == len(pages) - 1,
            }

    port = GatewayExecutionPort(PagedGateway())
    result = port.execute(request())
    if bad_first_digest:
        with pytest.raises(GatewayExecutionError, match="digest"):
            port.read_stdout(result, max_bytes=4)
    else:
        assert port.read_stdout(result, max_bytes=4) == expected


def test_absent_after_submit_response_loss_is_ambiguous_not_redispatched():
    client = FakeGateway(lose_submit=True, resolve_state='absent')
    port = GatewayExecutionPort(client)
    with pytest.raises(GatewayExecutionAmbiguous):
        port.execute(request())
    names = [name for name, _ in client.calls]
    assert names == ['execution.submit', 'execution.resolve']
    assert names.count('execution.submit') == 1


@pytest.mark.parametrize("delivery", ("reconciliation_required", "unknown", "in_progress"))
def test_terminal_process_without_committed_delivery_is_not_consumer_terminal(delivery):
    class NotDelivered(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["delivery_disposition"] = delivery
                value["recovery_required"] = False
            return is_error, value

    client = NotDelivered()
    port = GatewayExecutionPort(client, max_observations=3, poll_interval_seconds=0)
    with pytest.raises(GatewayExecutionAmbiguous, match="delivery"):
        port.execute(request())
    assert [name for name, _ in client.calls].count("execution.submit") == 1
    assert [name for name, _ in client.calls].count("execution.get") == 3


def test_terminal_process_with_outstanding_recovery_is_not_consumer_terminal():
    class NeedsRecovery(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["recovery_required"] = True
            return is_error, value

    port = GatewayExecutionPort(NeedsRecovery(), max_observations=2, poll_interval_seconds=0)
    with pytest.raises(GatewayExecutionAmbiguous):
        port.execute(request())


@pytest.mark.parametrize("delivery", (None, "delivered", True))
def test_terminal_delivery_requires_known_gateway_disposition(delivery):
    class InvalidDelivery(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["delivery_disposition"] = delivery
            return is_error, value

    port = GatewayExecutionPort(InvalidDelivery(), max_observations=2, poll_interval_seconds=0)
    with pytest.raises(GatewayExecutionError, match="delivery disposition"):
        port.execute(request())


def test_nonterminal_committed_delivery_is_a_contract_violation():
    class Contradictory(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["terminal"] = False
                value["delivery_disposition"] = "committed"
            return is_error, value

    with pytest.raises(GatewayExecutionError, match="contradicts"):
        GatewayExecutionPort(Contradictory()).execute(request())


def test_gateway_observation_cannot_rebind_operation_ref():
    class WrongOperation(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["operation_ref"] = "ordivon-exec:v1:runtime.windows:another-job"
            return is_error, value

    with pytest.raises(GatewayExecutionError, match="operation identity"):
        GatewayExecutionPort(WrongOperation()).execute(request())


def test_long_running_execution_is_client_polled_beyond_old_twenty_observation_ceiling():
    client = FakeGateway(working_observations=25)
    port = GatewayExecutionPort(client, max_observations=40, poll_interval_seconds=0)
    result = port.execute(request())
    assert result.state == 'succeeded'
    gets = [args for name, args in client.calls if name == 'execution.get']
    assert len(gets) == 26
    assert all('waitMs' not in args for args in gets)



def test_committed_terminal_with_incomplete_projection_is_not_consumer_terminal():
    """Runtime/Gateway committed physical result does not discharge Harness artifact identity."""
    class IncompleteProjection(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["artifact_count"] = 2
                value["artifact_ids"] = []
                value["artifact_projection_complete"] = False
            return is_error, value

    client = IncompleteProjection()
    port = GatewayExecutionPort(client, max_observations=3, poll_interval_seconds=0)
    with pytest.raises(GatewayExecutionAmbiguous, match="projection|delivery"):
        port.execute(request())
    names = [name for name, _ in client.calls]
    assert names.count("execution.submit") == 1
    assert names.count("execution.get") == 3


def test_delayed_complete_projection_is_consumed_without_redispatch():
    class DelayedProjection(FakeGateway):
        observations = 0

        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                self.observations += 1
                if self.observations == 1:
                    value["artifact_count"] = 2
                    value["artifact_ids"] = []
                    value["artifact_projection_complete"] = False
            return is_error, value

    client = DelayedProjection()
    result = GatewayExecutionPort(
        client, max_observations=3, poll_interval_seconds=0
    ).execute(request())
    assert result.artifact_ids == ("attempt-1.stdout", "attempt-1.result")
    assert [name for name, _ in client.calls].count("execution.submit") == 1
    assert [name for name, _ in client.calls].count("execution.get") == 2



@pytest.mark.parametrize(
    "patch",
    (
        {"artifact_projection_complete": "true"},
        {"artifact_projection_complete": None},
        {"artifact_count": True},
        {"artifact_count": 3},
    ),
)
def test_committed_terminal_rejects_typed_or_inconsistent_artifact_proof(patch):
    """The Gateway complete-artifact witness has a typed finite-set cardinality."""
    class InvalidArtifactWitness(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["artifact_count"] = 2
                value.update(patch)
            return is_error, value

    with pytest.raises(GatewayExecutionError, match="artifact"):
        GatewayExecutionPort(InvalidArtifactWitness()).execute(request())

@pytest.mark.parametrize(
    ("mutation", "reason"),
    (
        ({"operation_ref": "ordivon-exec:v1:runtime.windows:foreign"}, "operation"),
        ({"offset": 7}, "offset"),
        ({"native_id": "job-2"}, "native"),
        ({"owner_id": "runtime.linux"}, "owner"),
        ({"nativeId": "job-2"}, "conflicting"),
        ({"ownerId": "runtime.linux"}, "conflicting"),
        ({"nextOffset": 20}, "conflicting"),
        ({"next_offset": 20}, "offset"),
        ({"next_offset": True}, "offset"),
        ({"content": "甲", "next_offset": 1}, "offset"),
        ({"capability": "execution.linux"}, "capability"),
        ({"content": "\ud800"}, "UTF-8"),
        ({"content": "", "next_offset": 0, "eof": False}, "advance"),
        ({"eof": 1}, "eof"),
        ({"digest": None}, "digest"),
        ({"content": '{"standing":"other"}\n'}, "digest"),
    ),
)
def test_stdout_readback_rejects_foreign_operation_or_discontinuous_offset(
    mutation, reason
):
    """CEGAR: matching artifactId alone is not a source-bound byte stream."""
    class ForgedArtifact(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == "artifact.read":
                value.update(mutation)
            return is_error, value

    port = GatewayExecutionPort(ForgedArtifact())
    result = port.execute(request())
    with pytest.raises(GatewayExecutionError, match=reason):
        port.read_stdout(result)

@pytest.mark.parametrize(
    ("identity_field", "foreign_value"),
    (
        ("request_id", "foreign-request"),
        ("capability", "execution.linux"),
        ("workspace_id", "ws-foreign-recovery"),
        ("request_id", None),
        ("capability", None),
        ("workspace_id", None),
    ),
)
def test_lost_submit_response_rejects_foreign_gateway_resolution_identity(
    identity_field, foreign_value
):
    """A found Job cannot bind a different original request, route, or Workspace."""

    class ForeignResolution(FakeGateway):
        def call_tool(self, name, arguments):
            error, result = super().call_tool(name, arguments)
            if name == "execution.resolve":
                result.update(
                    request_id=arguments["requestId"],
                    capability=arguments["capability"],
                    workspace_id=request().workspace_id,
                )
                result[identity_field] = foreign_value
            return error, result

    client = ForeignResolution(lose_submit=True)
    with pytest.raises(GatewayExecutionAmbiguous, match="identity"):
        GatewayExecutionPort(client).execute(request())
    assert [name for name, _ in client.calls] == [
        "execution.submit", "execution.resolve"
    ]


@pytest.mark.parametrize('omit', (False, True))
def test_terminal_recovery_unknown_is_not_consumer_terminal(omit):
    class UnknownRecovery(FakeGateway):
        def call_tool(self, name, arguments):
            is_error, value = super().call_tool(name, arguments)
            if name == 'execution.get':
                if omit:
                    value.pop('recovery_required')
                else:
                    value['recovery_required'] = None
            return is_error, value

    client = UnknownRecovery()
    with pytest.raises(GatewayExecutionError, match='recoveryRequired'):
        GatewayExecutionPort(client).execute(request())
    assert [name for name, _ in client.calls] == ['execution.submit', 'execution.get']


@pytest.mark.parametrize(
    "inventory, count",
    (
        (None, 0),
        (False, 0),
        (0, 0),
        ("", 0),
        ({}, 0),
        ([" "], 1),
        ([""], 1),
        (["a", "a"], 2),
        (["a", "a"], None),
    ),
)
def test_complete_projection_requires_explicit_unique_artifact_ids(inventory, count):
    class InvalidInventory(FakeGateway):
        def call_tool(self, name, arguments):
            error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["artifact_ids"] = inventory
                value["artifact_count"] = count
            return error, value

    client = InvalidInventory()
    with pytest.raises(GatewayExecutionError, match="artifact ids"):
        GatewayExecutionPort(client).execute(request())
    assert [name for name, _ in client.calls] == ["execution.submit", "execution.get"]


@pytest.mark.parametrize("omit", (False, True))
def test_complete_empty_projection_requires_list_not_missing(omit):
    class EmptyInventory(FakeGateway):
        def call_tool(self, name, arguments):
            error, value = super().call_tool(name, arguments)
            if name == "execution.get":
                value["artifact_count"] = 0
                value["artifact_ids"] = []
                if omit:
                    value.pop("artifact_ids")
            return error, value

    client = EmptyInventory()
    port = GatewayExecutionPort(client)
    if omit:
        with pytest.raises(GatewayExecutionError, match="artifact ids"):
            port.execute(request())
    else:
        assert port.execute(request()).artifact_ids == ()
    assert [name for name, _ in client.calls] == ["execution.submit", "execution.get"]

class ObservationClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        assert seconds >= 0
        self.now += seconds


class TimedGateway(FakeGateway):
    """Replay a fixed terminal time, not a fixed number of reads."""

    def __init__(self, clock, ready_seconds, *, lost_submit=False, unsettled=False):
        super().__init__(lose_submit=lost_submit)
        self.clock = clock
        self.ready_seconds = ready_seconds
        self.unsettled = unsettled

    def call_tool(self, name, arguments):
        error, result = super().call_tool(name, arguments)
        if name != "execution.get":
            return error, result
        wait = arguments.get("waitMs", 0) / 1000
        if self.clock.now < self.ready_seconds:
            self.clock.sleep(min(wait, self.ready_seconds - self.clock.now))
        if self.clock.now < self.ready_seconds:
            return False, {"operation_ref": arguments["operationRef"], "native_id": "job-1",
                           "state": "working", "terminal": False}
        if self.unsettled:
            result["delivery_disposition"] = "in_progress"
        return error, result


@pytest.mark.parametrize("duration", [8.273, 26.081, 9.865, 68.788])
@pytest.mark.parametrize("lost_submit", [False, True])
def test_native_wait_reduces_reads_at_equal_budget(monkeypatch, duration, lost_submit):
    # Durations are fixed inputs to a controlled transport replay. The
    # terminal observation and retained artifact identity are unchanged.
    outcomes = []
    for wait in (0, 5000):
        clock = ObservationClock()
        monkeypatch.setattr(execution_port, "time", clock)
        client = TimedGateway(clock, duration, lost_submit=lost_submit)
        result = GatewayExecutionPort(client, observation_wait_ms=wait).execute(request())
        gets = [a for name, a in client.calls if name == "execution.get"]
        assert [n for n, _ in client.calls].count("execution.submit") == 1
        assert all(a["requestId"] == request().request_id for a in gets)
        assert all(a["capability"] == request().capability for a in gets)
        assert all(0 <= a.get("waitMs", 0) <= wait for a in gets)
        assert clock.now >= duration
        outcomes.append((result, len(gets), clock.now))
    baseline, native = outcomes
    assert baseline[0] == native[0]
    assert native[1] < baseline[1]
    assert native[2] <= baseline[2] + 1e-9
    print(f"duration={duration} loss={lost_submit} reads={baseline[1]}->{native[1]}")


@pytest.mark.parametrize("unsettled", [False, True])
def test_native_wait_does_not_turn_deadline_or_unsettled_effect_into_success(monkeypatch, unsettled):
    clock = ObservationClock()
    monkeypatch.setattr(execution_port, "time", clock)
    client = TimedGateway(clock, 1 if unsettled else 100, unsettled=unsettled)
    with pytest.raises(GatewayExecutionAmbiguous):
        GatewayExecutionPort(client, observation_wait_ms=5000).execute(request())
    assert clock.now <= 75.000001
    assert [n for n, _ in client.calls].count("execution.submit") == 1


@pytest.mark.parametrize("wait", [-1, 30001, True, 0.25])
def test_native_wait_rejects_invalid_budget(wait):
    with pytest.raises(ValueError, match="observation_wait_ms"):
        GatewayExecutionPort(FakeGateway(), observation_wait_ms=wait)


@pytest.mark.parametrize(
    ("commit", "retry", "retryable"),
    [
        ("not_started", "safe_same_request", True),
        ("not_started", "wait_then_retry", True),
        ("not_started", "observe_then_reassess", True),
        ("committed", "reconcile_first", False),
        ("unknown", "reconcile_first", False),
        ("not_committed", "never", False),
    ],
)
def test_runtime_recovery_evidence_survives_explicit_error(commit, retry, retryable):
    class Rejected(FakeGateway):
        def call_tool(self, name, arguments):
            if name != "execution.submit":
                return super().call_tool(name, arguments)
            self.calls.append((name, dict(arguments)))
            return True, {
                "gatewayOwnerId": "runtime.windows",
                "gatewayOwnerTool": "workspace.exec",
                "error": {
                    "origin": "runtime_core",
                    "code": "NATIVE_REJECTED",
                    "message": "native outcome detail",
                    "commitState": commit,
                    "retryClass": retry,
                    "retryable": retryable,
                    "retryAfterMs": 100,
                },
            }

    client = Rejected(resolve_state="found")
    expected = GatewayExecutionRejected if commit in {"not_started", "not_committed"} else GatewayExecutionAmbiguous
    with pytest.raises(expected) as captured:
        GatewayExecutionPort(client).execute(request())
    assert [name for name, _ in client.calls] == ["execution.submit"]
    detail = captured.value.runtime_error
    assert detail is not None
    assert (detail.commit_state, detail.retry_class, detail.retryable, detail.retry_after_ms) == (
        commit, retry, retryable, 100,
    )
    assert "native outcome detail" not in str(captured.value)


@pytest.mark.parametrize(
    "changed",
    [
        {"gatewayOwnerId": "host"},
        {"gatewayOwnerId": "runtime.linux"},
        {"gatewayOwnerId": "runtime.harness"},
        {"gatewayOwnerTool": "artifact.read"},
        {"retryClass": "future_retry_class"},
        {"retryAfterMs": True},
        {"retryAfterMs": -1},
        {"commitState": "imagined"},
    ],
)
def test_unqualified_owner_error_never_becomes_recovery_evidence(changed):
    wire = {
        "gatewayOwnerId": "runtime.windows",
        "gatewayOwnerTool": "workspace.exec",
        "error": {
            "origin": "runtime_core",
            "code": "NATIVE_REJECTED",
            "message": "native outcome detail",
            "commitState": "unknown",
            "retryClass": "reconcile_first",
            "retryable": False,
        },
    }
    for key, value in changed.items():
        target = wire if key.startswith("gateway") else wire["error"]
        target[key] = value

    class Rejected(FakeGateway):
        def call_tool(self, name, arguments):
            if name == "execution.submit":
                self.calls.append((name, dict(arguments)))
                return True, wire
            return super().call_tool(name, arguments)

    client = Rejected(resolve_state="found")
    with pytest.raises(GatewayExecutionAmbiguous) as captured:
        GatewayExecutionPort(client).execute(request())
    assert captured.value.runtime_error is None
    assert [name for name, _ in client.calls] == ["execution.submit"]


class OutcomeGateway(FakeGateway):
    def __init__(self, **outcome):
        super().__init__()
        self.outcome = outcome

    def call_tool(self, name, arguments):
        error, payload = super().call_tool(name, arguments)
        if name == 'execution.get':
            payload.update(self.outcome)
        return error, payload


@pytest.mark.parametrize('outcome', [
    {'execution_disposition': 'failed'},
    {'execution_disposition': None},
    {'execution_disposition': 'lost', 'state': 'lost'},
    {'execution_disposition': 'orphaned', 'state': 'orphaned'},
    {'exit_code': None},
    {'exit_code': 7},
    {'exitCode': False},
    {'executionDisposition': 'cancelled'},
    {'recoveryRequired': 0},
])
def test_committed_inventory_cannot_certify_an_incoherent_outcome(outcome):
    client = OutcomeGateway(**outcome)
    with pytest.raises(GatewayExecutionError):
        GatewayExecutionPort(client, max_observations=1).execute(request())
    assert [name for name, _ in client.calls] == ['execution.submit', 'execution.get']


@pytest.mark.parametrize('state', ['failed', 'timed_out', 'cancelled'])
def test_committed_failure_without_process_exit_is_still_a_receipt(state):
    client = OutcomeGateway(state=state, execution_disposition=state, exit_code=None)
    result = GatewayExecutionPort(client).execute(request())
    assert (result.state, result.exit_code) == (state, None)


@pytest.mark.parametrize("capability", ["execution.", "execution.future", "execution.linux:job", "execution.harness.extra", ""])
def test_undeclared_execution_name_cannot_create_target(capability):
    from ordivon_harness.plugin_gateway_effect import PluginGatewayExecutionGrant

    with pytest.raises(ValueError, match="capability"):
        replace(request(), capability=capability)
    with pytest.raises(ValueError, match="capability"):
        PluginGatewayExecutionGrant(capability, "ws", ("echo",))


@pytest.mark.parametrize("stage", ["execution.submit", "execution.resolve", "execution.get"])
@pytest.mark.parametrize("conflict", [
    {"operation_ref": "ordivon-exec:v1:runtime.linux:job-1"},
    {"ownerId": "runtime.linux"},
    {"owner_id": None},
    {"capability": "execution.harness"},
    {"native_id": "job-1:other", "operation_ref": "ordivon-exec:v1:runtime.windows:job-1:other"},
])
def test_route_conflict_never_advances_or_redispatches(stage, conflict):
    class Mismatched(FakeGateway):
        def call_tool(self, name, arguments):
            error, payload = super().call_tool(name, arguments)
            if name == stage:
                payload.update(conflict)
            return error, payload

    client = Mismatched(lose_submit=stage == "execution.resolve")
    expected = GatewayExecutionAmbiguous if stage == "execution.resolve" else GatewayExecutionError
    with pytest.raises(expected):
        GatewayExecutionPort(client).execute(request())
    assert [name for name, _ in client.calls] == (
        ["execution.submit"] if stage == "execution.submit" else ["execution.submit", stage]
    )


@pytest.mark.parametrize(("capability", "target"), [
    ("execution.windows", "runtime.windows"),
    ("execution.linux", "runtime.linux"),
    ("execution.harness", "runtime.harness"),
])
@pytest.mark.parametrize("lost", [True, False])
def test_exact_v1_target_reachable_after_submit_or_recovery(capability, target, lost):
    class Matching(FakeGateway):
        def call_tool(self, name, arguments):
            error, payload = super().call_tool(name, arguments)
            payload.update(capability=capability, ownerId=target,
                           operation_ref=f"ordivon-exec:v1:{target}:job-1")
            return error, payload

    client = Matching(lose_submit=lost)
    result = GatewayExecutionPort(client).execute(replace(request(), capability=capability))
    assert result.operation_ref == f"ordivon-exec:v1:{target}:job-1"
    assert [name for name, _ in client.calls].count("execution.submit") == 1
