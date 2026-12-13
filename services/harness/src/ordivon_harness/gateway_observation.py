from __future__ import annotations

from anc_canonical import JsonValue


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
