"""Bind one server-resolved Finance account-read purpose to the existing Runtime request key.

This module does not accept tool arguments, create a grant, use signing material,
dispatch an Attempt, or contact a venue. A stored key is never proof of *current*
permission. Callers live in the protected issuer, not the public MCP tool surface.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from mcp.server.context import ServerRequestContext

from .authzen_authorizer import AuthZenAuthorizerError, AuthZenPrincipalAuthorizer


@dataclass(frozen=True, slots=True, repr=False)
class FinanceReadBinding:
    """Non-secret historical binding; possessing or constructing it authorizes nothing."""

    issuer: str
    principal: str
    request_id: str
    carrier_generation: str
    worker_release: str

    @property
    def client_request_id(self) -> str:
        # The same already-authorized business cut always gets the same native
        # idempotency key. Preserve the operator request (do not mint a new one).
        identity = {
            "issuer": self.issuer,
            "subject": self.principal,
            "action": "finance.binance.read_account_configuration",
            "purpose": "futures_account_configuration",
            "nodeId": "linux-pg",
            "requestId": self.request_id,
        }
        raw = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        return "request:finance-prep:" + hashlib.sha256(raw).hexdigest()

    @property
    def proposal_cut_digest(self) -> str:
        """Include this in the immutable proposal. Rotation must conflict, not mint a Job."""
        cut = {
            "clientRequestId": self.client_request_id,
            "carrierGeneration": self.carrier_generation,
            "workerRelease": self.worker_release,
        }
        return (
            "sha256:"
            + hashlib.sha256(
                json.dumps(cut, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )

    async def require_current(
        self, authorizer: AuthZenPrincipalAuthorizer, ctx: ServerRequestContext[Any, Any]
    ) -> None:
        """Fresh PEP decision for this same cut; never a PG winner or atomic lease."""
        current = await authorize_finance_read_binding(
            authorizer,
            ctx,
            request_id=self.request_id,
            carrier_generation=self.carrier_generation,
            worker_release=self.worker_release,
        )
        if current != self:
            raise AuthZenAuthorizerError("FINANCE_OBSERVER_ORIGINAL_SUBJECT_MISMATCH")


async def authorize_finance_read_binding(
    authorizer: AuthZenPrincipalAuthorizer,
    ctx: ServerRequestContext[Any, Any],
    *,
    request_id: str,
    carrier_generation: str,
    worker_release: str,
) -> FinanceReadBinding:
    """Only the issuer supplies this operator-resolved tuple. Identity comes from the PEP."""
    identity = await authorizer.require_finance_binance_read(
        ctx,
        request_id=request_id,
        carrier_generation=carrier_generation,
        worker_release=worker_release,
    )
    return FinanceReadBinding(
        issuer=identity.issuer,
        principal=identity.principal,
        request_id=request_id,
        carrier_generation=carrier_generation,
        worker_release=worker_release,
    )
