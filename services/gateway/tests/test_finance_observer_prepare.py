"""Unit contracts; native signed ingress + real OPA + PG are in the offline joint qualification."""

import asyncio
from types import SimpleNamespace

import pytest

from ordivon_gateway.security.authzen_authorizer import AuthZenAuthorizerError
from ordivon_gateway.security.finance_observer_prepare import authorize_finance_read_binding
from ordivon_gateway.security.ingress_identity import IngressIdentity


def test_journal_key_is_stable_and_rechecks_original_subject():
    class PEP:
        def __init__(self):
            self.subject = IngressIdentity("principal:fixture-a", "fixture-issuer")
            self.calls = []

        async def require_finance_binance_read(self, ctx, **cut):
            self.calls.append((ctx, cut))
            if self.subject is None:
                raise AuthZenAuthorizerError("FINANCE_OBSERVER_READ_DENIED")
            return self.subject

    ctx, pep = SimpleNamespace(), PEP()
    cut = {
        "request_id": "d" * 32,
        "carrier_generation": "f" * 32,
        "worker_release": "sha256:" + "8" * 64,
    }
    first = asyncio.run(authorize_finance_read_binding(pep, ctx, **cut))
    replay = asyncio.run(authorize_finance_read_binding(pep, ctx, **cut))
    assert first.client_request_id == replay.client_request_id
    # Reauthorizing the *same* business request after a rotation must never mint
    # a new Runtime job key. The immutable proposal, not that key, must differ.
    for k, v in (("worker_release", "sha256:" + "9" * 64), ("carrier_generation", "9" * 32)):
        rotated = asyncio.run(authorize_finance_read_binding(pep, ctx, **{**cut, k: v}))
        assert rotated.client_request_id == first.client_request_id
        assert rotated.proposal_cut_digest != first.proposal_cut_digest
    assert replay.proposal_cut_digest == first.proposal_cut_digest
    assert pep.subject.principal not in first.client_request_id
    changed = asyncio.run(
        authorize_finance_read_binding(pep, ctx, **{**cut, "request_id": "e" * 32})
    )
    assert changed.client_request_id != first.client_request_id
    asyncio.run(first.require_current(pep, ctx))
    pep.subject = IngressIdentity("principal:fixture-b", "fixture-issuer")
    with pytest.raises(AuthZenAuthorizerError):
        asyncio.run(first.require_current(pep, ctx))
    assert pep.calls[-1] == (ctx, cut)
    pep.subject = None
    with pytest.raises(AuthZenAuthorizerError, match="FINANCE_OBSERVER_READ_DENIED"):
        asyncio.run(first.require_current(pep, ctx))
    with pytest.raises(AuthZenAuthorizerError, match="FINANCE_OBSERVER_READ_DENIED"):
        asyncio.run(authorize_finance_read_binding(pep, ctx, **cut))
