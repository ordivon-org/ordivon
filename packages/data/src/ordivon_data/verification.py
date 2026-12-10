"""Pure digest-evidence classification. No filesystem, network or authority effects."""

from __future__ import annotations


def digest_verdict(declared: str | None, observed: str | None) -> str:
    if declared is None or observed is None:
        return "UNKNOWN"
    return "VERIFIED" if declared == observed else "FALSIFIED"
