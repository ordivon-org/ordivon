"""Gateway-owned execution reference and local input grammar, independent of dispatch.

This is a source-local, pure wire-reference contract. It does not establish
Runtime ownership, admission, execution, or Security authorization.
"""

from __future__ import annotations

import re

MAX_WAIT_MS = 30_000
MAX_ARTIFACT_BYTES = 1_048_576
EXECUTION_REF = re.compile(
    r"^ordivon-exec:v1:(runtime\.(?:linux|windows|harness)):(\s*[^:\s][^:]*)$"
)


class GatewayError(RuntimeError):
    pass


CONTROL_CHARACTER = re.compile(r"[\u0000-\u001f\u007f-\u009f]")


def valid_artifact_id(value: str) -> bool:
    return bool(
        value.strip() and len(value.encode("utf-8")) <= 256 and not CONTROL_CHARACTER.search(value)
    )


def format_execution_ref(owner_id: str, native_id: str) -> str:
    return f"ordivon-exec:v1:{owner_id}:{native_id}"


def parse_execution_ref(value: str) -> tuple[str, str]:
    match = EXECUTION_REF.fullmatch(value)
    if match is None:
        raise GatewayError("invalid execution operationRef")
    return match[1], match[2]


def validate_observation_wait(wait_ms: int) -> None:
    if type(wait_ms) is not int or not 0 <= wait_ms <= MAX_WAIT_MS:
        raise GatewayError("waitMs must be an integer between 0 and 30000")


def validate_artifact_cursor(offset: int, max_bytes: int) -> None:
    if (
        type(offset) is not int
        or offset < 0
        or type(max_bytes) is not int
        or not 1 <= max_bytes <= MAX_ARTIFACT_BYTES
    ):
        raise GatewayError("artifact read requested an invalid range/cursor")
