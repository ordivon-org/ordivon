"""Generated semantic contracts for the storage-neutral materialization reducer."""

from __future__ import annotations

import pytest
from hypothesis import given, settings, strategies as st

from scripts.conversation_relay_carrier import (
    CarrierConflict,
    CarrierMaterializationReceipt,
    CarrierMaterializationRequest,
    MaterializationStanding as Standing,
    choose_reconciled_receipt,
)

STANDINGS = st.sampled_from(list(Standing))
AMBIGUOUS_STANDINGS = st.sampled_from(
    [
        Standing.UNKNOWN,
        Standing.PRE_EFFECT_FAILED,
        Standing.HUMAN_REQUIRED,
        Standing.SUBMIT_OBSERVED,
    ]
)
DIGESTS = st.binary(min_size=32, max_size=32).map(lambda b: "sha256:" + b.hex())
REQUESTS = st.builds(
    CarrierMaterializationRequest,
    st.uuids().map(str),
    DIGESTS,
    st.text(alphabet=st.characters(categories=("L", "N")), min_size=1, max_size=40),
)


def receipt(request, standing):
    return CarrierMaterializationReceipt(
        request.request_id,
        request.request_digest,
        standing,
        provider_conversation_coordinate="synthetic:conversation"
        if standing is Standing.BOUND
        else None,
        evidence_digest="sha256:" + "b" * 64
        if standing not in (Standing.PREPARED, Standing.UNKNOWN)
        else None,
        detail="observation unavailable" if standing is Standing.UNKNOWN else None,
    )


@given(REQUESTS, st.lists(AMBIGUOUS_STANDINGS, min_size=1, max_size=16))
@settings(max_examples=300, derandomize=True, database=None, deadline=None)
def test_observed_submit_cannot_become_resend_eligible(request, observations):
    current = receipt(request, Standing.SUBMIT_OBSERVED)
    for standing in observations:
        try:
            current = choose_reconciled_receipt(request, current, receipt(request, standing))
        except CarrierConflict:
            continue
        assert current.standing is Standing.SUBMIT_OBSERVED


@given(REQUESTS, STANDINGS, STANDINGS)
@settings(max_examples=250, derandomize=True, database=None, deadline=None)
def test_foreign_request_never_reconciles(request, first, second):
    other = CarrierMaterializationRequest(
        request.request_id + ":other", request.preparation_digest, request.bootstrap_prompt
    )
    with pytest.raises(CarrierConflict):
        choose_reconciled_receipt(request, receipt(request, first), receipt(other, second))


@given(
    REQUESTS,
    st.sampled_from([Standing.BOUND, Standing.READY_CONFIRMED, Standing.PRE_EFFECT_FAILED]),
)
@settings(max_examples=100, derandomize=True, database=None, deadline=None)
def test_terminal_replay_is_identity(request, standing):
    original = receipt(request, standing)
    assert choose_reconciled_receipt(request, original, original) == original
