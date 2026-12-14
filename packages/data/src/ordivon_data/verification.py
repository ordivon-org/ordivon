"""Pure digest-evidence classification. No filesystem, network or authority effects."""

from __future__ import annotations

from typing import Literal

DigestVerdict = Literal["UNKNOWN", "VERIFIED", "FALSIFIED"]


def digest_verdict(declared: str | None, observed: str | None) -> DigestVerdict:
    if declared is None or observed is None:
        return "UNKNOWN"
    return "VERIFIED" if declared == observed else "FALSIFIED"
