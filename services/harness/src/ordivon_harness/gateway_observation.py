from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from anc_canonical import JsonValue


@dataclass(frozen=True, slots=True)
class GatewayExecutionRoute:
    """V1 consumer expectations only. No transport, credentials or authorization."""

    capability: str
    target: str
    issuer_bound: bool = False

    def matches_job(self, operation_ref: str, native_id: str) -> bool:
        return (
            bool(native_id)
            and ":" not in native_id
            and operation_ref == f"ordivon-exec:v1:{self.target}:{native_id}"
        )

    def check_labels(
        self, payload: dict[str, JsonValue], *, error: type[Exception]
    ) -> None:
        # Older execution receipts identify the target only in operationRef.
        if "capability" in payload and payload["capability"] != self.capability:
            raise error("Gateway capability conflicts with original execution identity")
        if "owner_id" in payload or "ownerId" in payload:
            if gateway_field(payload, "owner_id", "ownerId", error=error) != self.target:
                raise error("Gateway target conflicts with original execution identity")


# Harness consumes the public V1 wire pairs. A prefix has no routing meaning.
_EXECUTION_ROUTES = MappingProxyType({
    route.capability: route for route in (
        GatewayExecutionRoute("execution.linux", "runtime.linux"),
        GatewayExecutionRoute("execution.windows", "runtime.windows"),
        GatewayExecutionRoute("execution.harness", "runtime.harness", issuer_bound=True),
    )
})


def execution_route(
    capability: object, *, error: type[Exception] = ValueError
) -> GatewayExecutionRoute:
    if not isinstance(capability, str) or capability not in _EXECUTION_ROUTES:
        raise error("Gateway execution capability has no supported V1 route")
    return _EXECUTION_ROUTES[capability]


def gateway_field(
    payload: dict[str, JsonValue], snake: str, camel: str, *, error: type[Exception]
) -> JsonValue | None:
    # A single source observation must not express two contradictory facts
    # merely by including both valid wire spellings. All four Gateway
    # execution endpoints share this one decoder; no extra state/authority.
    if snake in payload and camel in payload:
        primary, secondary = payload[snake], payload[camel]
        # JSON boolean and integer tokens never mean the same thing:
        # Python's False == 0 / True == 1 cannot stand in as wire identity.
        if type(primary) is not type(secondary) or primary != secondary:
            raise error(
                f"Gateway {snake}/{camel} has conflicting source aliases"
            )
    if snake in payload:
        return payload[snake]
    return payload.get(camel)


# Only these physical Runtime outcomes can support a committed result. Lost or
# orphaned are distinct UNKNOWN states; the Gateway cannot turn them into a
# successful Tool observation by asserting artifact_projection_complete.
_GATEWAY_CONCLUSIVE_EXECUTION_RESOLUTIONS = frozenset(
    {"succeeded", "failed", "timed_out", "cancelled"}
)


def validate_job_outcome(
    state: str,
    disposition: JsonValue | None,
    exit_code: JsonValue | None,
    *,
    terminal: bool,
    committed: bool,
    error: type[Exception],
) -> None:
    if disposition is not None and not isinstance(disposition, str):
        raise error("Gateway executionDisposition is invalid")
    if not terminal:
        if committed:
            raise error("Gateway non-terminal observation contradicts committed delivery")
        return
    if disposition is not None and state != disposition:
        raise error("Gateway terminal state conflicts with executionDisposition")
    if not committed:
        return
    if disposition not in _GATEWAY_CONCLUSIVE_EXECUTION_RESOLUTIONS:
        raise error("Gateway committed executionDisposition lacks conclusive Runner evidence")
    if disposition == "succeeded" and (type(exit_code) is not int or exit_code != 0):
        raise error("Gateway succeeded execution lacks verified zero exitCode")
    if exit_code is not None and type(exit_code) is not int:
        raise error("Gateway observation exit code is invalid")
