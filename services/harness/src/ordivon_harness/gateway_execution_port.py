from __future__ import annotations

from dataclasses import dataclass
import hashlib
import time
from typing import Literal

from anc_canonical import CanonicalError, JsonValue, validate_digest, validate_json_value

from .gateway_observation import execution_route, gateway_field, validate_job_outcome
from .mcp_http_client import HarnessMcpClient, McpToolResponseLost
from .runtime_port import HarnessRuntimeErrorDetail


_RUNTIME_TOOLS = {
    'execution.submit': ('workspace.exec',),
    'execution.resolve': ('job.list',),
    'execution.get': ('job.observe',),
    'artifact.read': ('artifact.read',),
}


@dataclass(frozen=True, slots=True)
class GatewayRecoveryRead:
    tool: Literal['capability.describe', 'execution.resolve']
    capability: str
    request_id: str | None = None

    def to_dict(self) -> dict[str, JsonValue]:
        arguments: dict[str, JsonValue] = {'capability': self.capability}
        if self.request_id is not None:
            arguments['requestId'] = self.request_id
        return {'tool': self.tool, 'effect': 'read', 'arguments': arguments}


class GatewayExecutionError(RuntimeError):
    def __init__(
        self, message: str = '', *, runtime_error: HarnessRuntimeErrorDetail | None = None,
        recovery_read: GatewayRecoveryRead | None = None,
    ) -> None:
        super().__init__(message)
        # Diagnostic evidence only. Callers still need the original operation's readback.
        self.runtime_error = runtime_error
        self.recovery_read = recovery_read


class GatewayExecutionRejected(GatewayExecutionError):
    """A qualified Runtime response reports no commitment for this proposal."""


class GatewayExecutionAmbiguous(GatewayExecutionError):
    pass


def _field(payload: dict[str, JsonValue], snake: str, camel: str):
    return gateway_field(payload, snake, camel, error=GatewayExecutionError)


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise GatewayExecutionError(f'Gateway {label} is missing or invalid')
    return value


@dataclass(frozen=True, slots=True)
class GatewayExecutionRequest:
    capability: str
    request_id: str
    workspace_id: str
    executable: str
    args: tuple[str, ...]
    cwd_relative: str = '.'
    context: str | None = None
    env: tuple[tuple[str, str], ...] = ()
    timeout_ms: int | None = None

    def __post_init__(self) -> None:
        for value, label in (
            (self.capability, 'capability'),
            (self.request_id, 'request id'),
            (self.workspace_id, 'workspace id'),
            (self.executable, 'executable'),
            (self.cwd_relative, 'cwdRelative'),
        ):
            if not value or value != value.strip():
                raise ValueError(f'Gateway {label} must be non-empty and trimmed')
        execution_route(self.capability)
        if any(not isinstance(item, str) for item in self.args):
            raise ValueError('Gateway args must be strings')
        if self.context is not None and (not self.context or self.context != self.context.strip()):
            raise ValueError('Gateway context must be trimmed')
        if self.timeout_ms is not None and (
            type(self.timeout_ms) is not int or not 1 <= self.timeout_ms <= 900_000
        ):
            raise ValueError('Gateway timeout must be between 1 and 900000 ms')
        keys = [key for key, _ in self.env]
        if len(keys) != len(set(keys)):
            raise ValueError('Gateway env keys must be unique')

    def submit_arguments(self) -> dict[str, JsonValue]:
        value: dict[str, JsonValue] = {
            'capability': self.capability,
            'requestId': self.request_id,
            'workspaceId': self.workspace_id,
            'executable': self.executable,
            'args': list(self.args),
            'cwdRelative': self.cwd_relative,
        }
        if self.context is not None:
            value['context'] = self.context
        if self.env:
            value['env'] = {key: item for key, item in self.env}
        if self.timeout_ms is not None:
            value['timeoutMs'] = self.timeout_ms
        return value


@dataclass(frozen=True, slots=True)
class GatewayExecutionResult:
    operation_ref: str
    native_id: str
    state: str
    exit_code: int | None
    artifact_ids: tuple[str, ...]
    recovery_required: bool
    # Preserve the identity that the Gateway verified at submission.
    request_id: str
    capability: str
    submission_source: Literal['receipt', 'resolved_after_timeout'] = 'receipt'


def _submission_read(
    request: GatewayExecutionRequest, detail: HarnessRuntimeErrorDetail, hint: object,
) -> GatewayRecoveryRead | None:
    if (
        request.capability != 'execution.linux'
        or detail.commit_state != 'not_committed'
        or detail.retry_class != 'never'
        or detail.retryable
    ):
        return None
    if detail.code == 'AUTHORIZATION_DENIED' and detail.field == 'execution.executionProfile':
        read = GatewayRecoveryRead('capability.describe', request.capability)
    elif detail.code == 'IDEMPOTENCY_CONFLICT' and detail.field is None:
        read = GatewayRecoveryRead('execution.resolve', request.capability, request.request_id)
    else:
        return None
    if hint != {
        'tool': read.tool, 'effect': 'read',
        'contextSource': 'route_default' if request.context is None else 'explicit',
        'originalInputs': ['capability'] if read.request_id is None else ['capability', 'requestId'],
    }:
        return None
    return read


class GatewayExecutionPort:
    def __init__(
        self,
        client: HarnessMcpClient,
        *,
        max_observations: int = 4096,
        poll_interval_seconds: float = 0.25,
        observation_wait_ms: int = 0,
    ) -> None:
        if max_observations < 1:
            raise ValueError('max_observations must be positive')
        if not 0 <= poll_interval_seconds <= 5:
            raise ValueError('poll_interval_seconds must be between 0 and 5')
        if type(observation_wait_ms) is not int or not 0 <= observation_wait_ms <= 30_000:
            raise ValueError('observation_wait_ms must be between 0 and 30000')
        self.observation_wait_ms = observation_wait_ms
        self.client = client
        self.max_observations = max_observations
        self.poll_interval_seconds = poll_interval_seconds

    def _call(
        self, name: str, arguments: dict[str, JsonValue], *,
        submission: GatewayExecutionRequest | None = None,
    ) -> dict[str, JsonValue]:
        route = execution_route(arguments.get('capability'), error=GatewayExecutionError)
        is_error, payload = self.client.call_tool(name, arguments)
        if type(is_error) is not bool or not isinstance(payload, dict):
            raise GatewayExecutionError('Gateway MCP returned a malformed result')
        if is_error:
            detail = None
            if (
                payload.get('gatewayOwnerId') == route.target
                and payload.get('gatewayOwnerTool') in _RUNTIME_TOOLS.get(name, ())
            ):
                detail = HarnessRuntimeErrorDetail.from_owner_wire(payload.get('error'))
            message = f'Gateway MCP {name} returned an error result'
            if submission is not None:
                if detail is not None and detail.commit_state in ('not_started', 'not_committed'):
                    raise GatewayExecutionRejected(
                        message, runtime_error=detail,
                        recovery_read=_submission_read(submission, detail, payload.get('gatewayRecovery')),
                    )
                raise GatewayExecutionAmbiguous(message, runtime_error=detail)
            raise GatewayExecutionError(message, runtime_error=detail)
        if 'error' in payload:
            raise GatewayExecutionError('Gateway MCP success contains an error')
        validate_json_value(payload)
        return payload

    def _resolve_after_submit_loss(
        self, request: GatewayExecutionRequest, error: McpToolResponseLost
    ) -> tuple[str, str]:
        try:
            resolution = self._call(
                'execution.resolve',
                {'capability': request.capability, 'requestId': request.request_id},
            )
        except Exception as resolve_error:
            raise GatewayExecutionAmbiguous(
                f'Gateway submit response lost and resolution failed: {type(resolve_error).__name__}',
            ) from error
        standing = _required_text(resolution.get('resolution'), 'execution resolution')
        if standing != 'found':
            raise GatewayExecutionAmbiguous(
                f'Gateway submit response lost; resolution is {standing}; redispatch forbidden',
            ) from error
        if (
            _field(resolution, 'request_id', 'requestId') != request.request_id
            or resolution.get('capability') != request.capability
            or _field(resolution, 'workspace_id', 'workspaceId') != request.workspace_id
        ):
            raise GatewayExecutionAmbiguous(
                'Gateway submit response lost; recovered request/capability/workspace identity '
                'does not match the original execution; redispatch forbidden',
            ) from error
        operation_ref = _required_text(
            _field(resolution, 'operation_ref', 'operationRef'), 'operationRef'
        )
        native_id = _required_text(_field(resolution, 'native_id', 'nativeId'), 'nativeId')
        route = execution_route(request.capability)
        route.check_labels(resolution, error=GatewayExecutionAmbiguous)
        if not route.matches_job(operation_ref, native_id):
            raise GatewayExecutionAmbiguous(
                'Gateway resolution conflicts with original operation identity'
            ) from error
        return operation_ref, native_id

    def execute(self, request: GatewayExecutionRequest) -> GatewayExecutionResult:
        route = execution_route(request.capability)
        try:
            receipt = self._call('execution.submit', request.submit_arguments(), submission=request)
        except McpToolResponseLost as error:
            operation_ref, native_id = self._resolve_after_submit_loss(request, error)
            submission_source = 'resolved_after_timeout'
        except GatewayExecutionError:
            raise
        except Exception as error:
            raise GatewayExecutionAmbiguous(
                'Gateway submission failed without a qualified response'
            ) from error
        else:
            submission_source = 'receipt'
            operation_ref = _required_text(
                _field(receipt, 'operation_ref', 'operationRef'), 'operationRef'
            )
            native_id = _required_text(_field(receipt, 'native_id', 'nativeId'), 'nativeId')
            route.check_labels(receipt, error=GatewayExecutionError)
            if not route.matches_job(operation_ref, native_id):
                raise GatewayExecutionError('Gateway receipt conflicts with operation identity')

        last: dict[str, JsonValue] | None = None
        execution_budget = (request.timeout_ms or 60_000) / 1000 + 15.0
        deadline = time.monotonic() + execution_budget
        for _ in range(self.max_observations):
            started = time.monotonic()
            remaining = deadline - started
            if remaining <= 0:
                break
            arguments: dict[str, JsonValue] = {
                'operationRef': operation_ref,
                'eventLimit': 10,
                'requestId': request.request_id,
                'capability': request.capability,
            }
            # Delegate waiting to the existing Owner change-or-terminal
            # observation. A caller must bind this to its transport budget.
            wait_ms = min(self.observation_wait_ms, int(remaining * 1000))
            if wait_ms:
                arguments['waitMs'] = wait_ms
            last = self._call('execution.get', arguments)

            def pace_retry() -> bool:
                # Fast unchanged or terminal-but-unsettled projections can
                # still return immediately. Preserve pacing, but do not add
                # a second wait after a blocking Owner observation.
                now = time.monotonic()
                remaining = deadline - now
                if remaining <= 0:
                    return False
                delay = min(remaining, self.poll_interval_seconds - (now - started))
                if delay > 0:
                    time.sleep(delay)
                return True

            route.check_labels(last, error=GatewayExecutionError)
            if _field(last, 'operation_ref', 'operationRef') != operation_ref:
                raise GatewayExecutionError('Gateway observation changed operation identity')
            observed_native = _required_text(
                _field(last, 'native_id', 'nativeId'), 'observation nativeId'
            )
            if observed_native != native_id:
                raise GatewayExecutionError('Gateway observation changed native execution identity')
            terminal = _field(last, 'terminal', 'terminal')
            delivery = _field(last, 'delivery_disposition', 'deliveryDisposition')
            if type(terminal) is not bool:
                raise GatewayExecutionError('Gateway observation omitted terminal')
            state = _required_text(last.get('state'), 'execution state')
            exit_code = _field(last, 'exit_code', 'exitCode')
            validate_job_outcome(
                state, _field(last, 'execution_disposition', 'executionDisposition'), exit_code,
                terminal=terminal, committed=delivery == 'committed', error=GatewayExecutionError,
            )
            if terminal is True:
                # The physical Runner can finish before durable Gateway
                # delivery. Process completion alone is not consumer evidence.
                if delivery not in {
                    'committed', 'reconciliation_required', 'unknown', 'in_progress'
                }:
                    raise GatewayExecutionError('Gateway terminal delivery disposition is invalid')
                recovery = _field(last, 'recovery_required', 'recoveryRequired')
                if type(recovery) is not bool:
                    raise GatewayExecutionError('Gateway observation recoveryRequired is invalid')
                if recovery or delivery != 'committed':
                    if not pace_retry():
                        break
                    continue
                projection_complete = _field(
                    last, 'artifact_projection_complete', 'artifactProjectionComplete'
                )
                if type(projection_complete) is not bool:
                    raise GatewayExecutionError(
                        'Gateway artifact projection completeness is invalid'
                    )
                if not projection_complete:
                    # Physical terminal and durable delivery do not guarantee the
                    # projection of exact artifact identities. Observation may
                    # converge; it must never trigger a second execution.submit.
                    if not pace_retry():
                        break
                    continue
                artifact_ids = _field(last, 'artifact_ids', 'artifactIds')
                if (
                    not isinstance(artifact_ids, list)
                    or any(not isinstance(item, str) or not item.strip() for item in artifact_ids)
                    or len(set(artifact_ids)) != len(artifact_ids)
                ):
                    raise GatewayExecutionError('Gateway observation artifact ids are invalid')
                artifact_count = _field(last, 'artifact_count', 'artifactCount')
                if artifact_count is not None and (
                    type(artifact_count) is not int
                    or artifact_count < 0
                    or artifact_count != len(artifact_ids)
                ):
                    raise GatewayExecutionError(
                        'Gateway complete artifact count disagrees with exact ids'
                    )
                return GatewayExecutionResult(
                    operation_ref=operation_ref,
                    native_id=native_id,
                    state=state,
                    exit_code=exit_code,
                    artifact_ids=tuple(artifact_ids),
                    recovery_required=recovery,
                    request_id=request.request_id,
                    capability=request.capability,
                    submission_source=submission_source,
                )
            if delivery not in {None, 'reconciliation_required', 'unknown', 'in_progress'}:
                raise GatewayExecutionError('Gateway observation has invalid delivery disposition')
            if not pace_retry():
                break
        state = last.get('state') if isinstance(last, dict) else None
        raise GatewayExecutionAmbiguous(
            f'Gateway execution remained non-terminal or delivery not reconciled after bounded observation; state={state}'
        )

    def read_stdout(self, result: GatewayExecutionResult, *, max_bytes: int = 1_048_576) -> str:
        if type(max_bytes) is not int or not 1 <= max_bytes <= 1_048_576:
            raise GatewayExecutionError('Gateway artifact maxBytes must be between 1 and 1048576')
        capability = _required_text(result.capability, 'capability')
        route = execution_route(capability, error=GatewayExecutionError)
        native_id = _required_text(result.native_id, 'nativeId')
        if not route.matches_job(result.operation_ref, native_id):
            raise GatewayExecutionError('Gateway stdout operation conflicts with capability or Job')
        stdout = [item for item in result.artifact_ids if item.endswith('.stdout')]
        if len(stdout) != 1:
            raise GatewayExecutionError(
                f'Gateway execution must expose exactly one stdout artifact; observed={stdout}'
            )
        artifact_id = stdout[0]
        offset = 0
        chunks: list[str] = []
        expected_digest: str | None = None
        hasher = hashlib.sha256()
        while True:
            try:
                payload = self._call(
                    'artifact.read',
                    {
                        'operationRef': result.operation_ref,
                        'artifactId': artifact_id,
                        'requestId': result.request_id,
                        'capability': result.capability,
                        'offset': offset,
                        'maxBytes': max_bytes,
                    },
                )
            except CanonicalError as error:
                raise GatewayExecutionError('Gateway artifact read invalid UTF-8 JSON') from error
            observed_operation = _field(payload, 'operation_ref', 'operationRef')
            if observed_operation != result.operation_ref:
                raise GatewayExecutionError('Gateway artifact read changed operation identity')
            if _field(payload, 'native_id', 'nativeId') != native_id:
                raise GatewayExecutionError('Gateway artifact read changed native Job identity')
            if _field(payload, 'owner_id', 'ownerId') != route.target:
                raise GatewayExecutionError('Gateway artifact read changed owner identity')
            route.check_labels(payload, error=GatewayExecutionError)
            observed_offset = payload.get('offset')
            if type(observed_offset) is not int or observed_offset != offset:
                raise GatewayExecutionError('Gateway artifact read offset does not match request')
            observed_id = _field(payload, 'artifact_id', 'artifactId')
            if observed_id != artifact_id:
                raise GatewayExecutionError('Gateway artifact read changed artifact identity')
            content = payload.get('content')
            if not isinstance(content, str):
                raise GatewayExecutionError('Gateway artifact read omitted text content')
            data = content.encode('utf-8')
            eof = payload.get('eof')
            if type(eof) is not bool:
                raise GatewayExecutionError('Gateway artifact read invalid eof')
            next_offset = _field(payload, 'next_offset', 'nextOffset')
            if type(next_offset) is not int or next_offset != offset + len(data):
                raise GatewayExecutionError('Gateway artifact next offset conflicts with UTF-8 bytes')
            if len(data) > max_bytes:
                raise GatewayExecutionError('Gateway artifact page exceeded maxBytes')
            if not eof and not data:
                raise GatewayExecutionError('Gateway artifact pagination did not advance')

            # Each page carries the digest of the entire retained stdout, not of its slice.
            digest = payload.get('digest')
            if expected_digest is None:
                try:
                    expected_digest = validate_digest(digest, 'artifact digest')
                except ValueError as error:
                    raise GatewayExecutionError('Gateway artifact digest is invalid') from error
            elif digest != expected_digest:
                raise GatewayExecutionError('Gateway artifact digest changed during pagination')
            hasher.update(data)
            chunks.append(content)
            if eof:
                if digest != 'sha256:' + hasher.hexdigest():
                    raise GatewayExecutionError('Gateway stdout bytes conflict with artifact digest')
                return ''.join(chunks)
            offset = next_offset


__all__ = [
    'GatewayExecutionAmbiguous',
    'GatewayExecutionError',
    'GatewayExecutionPort',
    'GatewayExecutionRequest',
    'GatewayExecutionResult',
    'GatewayExecutionRejected',
    'GatewayRecoveryRead',
]
