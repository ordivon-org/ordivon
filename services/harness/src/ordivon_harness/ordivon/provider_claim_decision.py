"""One same-Call claim decision port, no new writer or dispatch permission."""
from __future__ import annotations

from enum import StrEnum
import json
from pathlib import Path
import subprocess

from anc_canonical import canonical_bytes

from ..protocol import HarnessProviderCallStatus
from ..store_errors import HarnessStoreError


class ClaimDisposition(StrEnum):
    REPLAY_TERMINAL = "replay_terminal"
    REPLAY_HOLDER = "replay_holder"
    HELD = "held"
    SUPERSEDE_EXPIRED = "supersede_expired"
    RECONCILE = "reconcile"


def classify_same_call_claim(store, record, holder_id: str, now_ms: int) -> ClaimDisposition:
    """Record was read via original Store; native decision is not a lease.

    Preserve the original reference path when no binary was selected. A
    selected native failure never silently falls back to Python.
    """
    binary = getattr(store, "_native_provider_binary", None)
    if binary is None:
        if record.status in {
            HarnessProviderCallStatus.COMPLETED,
            HarnessProviderCallStatus.FAILED,
            HarnessProviderCallStatus.UNKNOWN,
        }:
            return ClaimDisposition.REPLAY_TERMINAL
        if record.status is HarnessProviderCallStatus.DISPATCHING:
            return ClaimDisposition.RECONCILE
        if record.status is HarnessProviderCallStatus.CLAIMED:
            if record.holder_id == holder_id:
                return ClaimDisposition.REPLAY_HOLDER
            if now_ms <= record.expires_at_ms:
                return ClaimDisposition.HELD
            return ClaimDisposition.SUPERSEDE_EXPIRED
        raise HarnessStoreError("unsupported Provider Call status")
    if not Path(binary).is_absolute() or type(now_ms) is not int or now_ms < 0:
        raise HarnessStoreError("invalid native Provider decision configuration")
    request = {
        "record": record.to_dict(), "recordDigest": record.digest,
        "holderId": holder_id, "nowMs": str(now_ms),
    }
    try:
        result = subprocess.run(
            [binary, "--provider-claim"], input=canonical_bytes(request),
            capture_output=True, timeout=5, check=False, env={},
        )
        if result.returncode != 0:
            raise HarnessStoreError("native Provider decision rejected")
        response = json.loads(result.stdout)
        if set(response) != {"recordDigest", "holderId", "nowMs", "disposition"} or any(
            response[key] != request[key] for key in ("recordDigest", "holderId", "nowMs")
        ):
            raise ValueError("native Provider decision binding mismatch")
        return ClaimDisposition(response["disposition"])
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError) as error:
        raise HarnessStoreError("native Provider decision unavailable") from error
