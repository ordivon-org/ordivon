"""Provider-attested authority facts for one credential. No policy, no numbers.

Separated on purpose from every trading question. This module answers only what the
venue says about a key:

  standing        did the venue attest the grant set at all
  readAuthority   may the key read private data
  offVenueEgress  may the key move value off the venue (withdrawal)

Everything else -- envelopes, balances, notionals, venue minima, role separation,
"safe" or "enough" -- is policy or trading, belongs to another module, and must be a
caller input. Nothing here invents a threshold or a default.
"""

from __future__ import annotations

from typing import Any

ATTESTED = "ATTESTED"
ATTESTATION_UNAVAILABLE = "ATTESTATION_UNAVAILABLE"

READ_ATTESTED = "READ_ATTESTED"
READ_UNATTESTED = "READ_UNATTESTED"

EGRESS_ABSENT = "OFF_VENUE_EGRESS_ABSENT"
EGRESS_POSSIBLE = "OFF_VENUE_EGRESS_POSSIBLE"
EGRESS_UNKNOWN = "OFF_VENUE_EGRESS_UNKNOWN"


def authority_facts(record: Any) -> dict[str, Any]:
    """Project one provider attestation into authority facts.

    An absent grant field is UNKNOWN, never "safe": only an explicit
    ``enableWithdrawals: false`` proves the absence of off-venue egress.
    """
    observed = record.get("observed") if isinstance(record, dict) else None
    if not isinstance(observed, dict) or record.get("standing") != ATTESTED:
        return {
            "standing": ATTESTATION_UNAVAILABLE,
            "readAuthority": READ_UNATTESTED,
            "offVenueEgress": EGRESS_UNKNOWN,
            "keyIdentity": None,
            "observedGrants": {},
        }
    withdrawals = observed.get("enableWithdrawals")
    if withdrawals is True:
        egress = EGRESS_POSSIBLE
    elif withdrawals is False:
        egress = EGRESS_ABSENT
    else:
        egress = EGRESS_UNKNOWN
    return {
        "standing": ATTESTED,
        "readAuthority": READ_ATTESTED if observed.get("enableReading") is True else READ_UNATTESTED,
        "offVenueEgress": egress,
        "keyIdentity": record.get("fingerprint"),
        "observedGrants": dict(observed),
    }
