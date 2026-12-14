"""Regression: contradictory Provider usage must not silently undercharge a Run.

The historical original-PG PAUSED-resume consumer is validated separately;
these tests guard the pure normalizer used by fresh and reopened Runs.
"""
from __future__ import annotations

from itertools import product

import pytest

from ordivon_harness.ordivon.loop import _usage_total_tokens


# Each candidate is either a measured total or a sum from one complete
# counter family. An independent witness enumeration defines the envelope;
# cache/reasoning counters and cross-family partial pairs contribute nothing.
_TOTAL = ("total_tokens", "totalTokens")
_FAMILIES = (
    (("prompt_tokens", "promptTokens"), ("completion_tokens", "completionTokens")),
    (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens")),
)
_KEYS = _TOTAL + tuple(key for family in _FAMILIES for aliases in family for key in aliases)


def _candidate_witnesses(usage):
    def measured(key):
        value = usage.get(key)
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    totals = [usage[key] for key in _TOTAL if measured(key)]
    pairs = [
        usage[left] + usage[right]
        for inputs, outputs in _FAMILIES
        for left, right in product(inputs, outputs)
        if measured(left) and measured(right)
    ]
    return totals + pairs


def _assert_envelope(usage):
    witnesses = _candidate_witnesses(usage)
    observed = _usage_total_tokens(usage)
    if not witnesses:
        assert observed is None, usage
    else:
        assert type(observed) is int, (usage, observed)
        assert observed in witnesses, (usage, observed, witnesses)
        assert all(observed >= witness for witness in witnesses), (usage, observed, witnesses)
    return observed


def test_provider_usage_envelope_and_representation_laws():
    # Exhaust all ten alias-presence bits. Distinct counts make permutations,
    # alias maxima, incomplete families and competing totals observable.
    swaps = {
        key: other
        for a, b in zip(_KEYS[::2], _KEYS[1::2])
        for key, other in ((a, b), (b, a))
    }
    for presence in product((False, True), repeat=len(_KEYS)):
        usage = {key: 17 + i * 7 for i, key in enumerate(_KEYS) if presence[i]}
        observed = _assert_envelope(usage)
        assert _assert_envelope({swaps[key]: value for key, value in usage.items()}) == observed
        assert _assert_envelope(dict(reversed(tuple(usage.items())))) == observed
        assert _assert_envelope({**usage, "cached_tokens": 10**100, "reasoning_tokens": 10**100}) == observed
        # Adding a new measured total above the old envelope makes it the
        # exact envelope, without changing any independently reported pair.
        higher = 0 if observed is None else observed + 1
        assert _assert_envelope({**usage, "totalTokens": higher}) == higher


@pytest.mark.parametrize(("input_family", "output_family"), tuple(product(_FAMILIES, repeat=2)))
def test_provider_usage_numeric_domain_and_family_separation(input_family, output_family):
    # Finite JSON-domain matrix, including bool/int distinction, arbitrary
    # precision, malformed values, and intentionally incomplete cross-families.
    values = (None, False, True, -1, 0, 1, 2**64, 10**100, "7", 1.0, {}, [])
    for left, right, total in product(input_family[0], output_family[1], _TOTAL):
        for a, b, c in product(values, repeat=3):
            _assert_envelope({left: a, right: b, total: c})


@pytest.mark.skipif(
    not __import__("os").environ.get("HARNESS_PG_TEST_DSN"),
    reason="requires isolated original PostgreSQL test authority",
)
def test_original_pg_public_run_budget_rejects_contradictory_usage() -> None:
    """An actual PG Run cannot PAUSE with an undercharged Provider Call."""
    from dataclasses import replace

    from tests.pg_test_support import isolated_harness_schema
    from tests.test_r3_supported_agent_run import FixedClock, contract, needs_input
    from ordivon_harness.agent_run import HarnessAgentRun
    from ordivon_harness.ordivon.model import ScriptedTurnAdapter

    with isolated_harness_schema() as (dsn, schema):
        original = contract("r17-contradictory-usage-fresh")
        bounded = replace(original, budget={**original.budget, "maxTotalTokens": 50})
        turn = replace(
            needs_input("model-call:r17-contradictory-fresh"),
            usage={"total_tokens": 0, "input_tokens": 90, "output_tokens": 60},
        )
        clock = FixedClock()
        run = HarnessAgentRun.create(
            dsn, schema, bounded, lambda _: ScriptedTurnAdapter((turn,)),
            clock_ms=clock, monotonic_ms=clock,
        )
        result = run.run(({"role": "user", "content": "test budget"},))
        assert result.loop_result.stop_code.value == "budget_exhausted"
        assert not result.paused
        assert run.doctor()["healthy"] is True


@pytest.mark.skipif(
    not __import__("os").environ.get("HARNESS_PG_TEST_DSN"),
    reason="requires isolated original PostgreSQL test authority",
)
def test_original_pg_reopen_reconciles_historical_undercharge_before_provider_call() -> None:
    """A historical PAUSED total=0 cannot authorize another model effect."""
    from dataclasses import replace
    from unittest.mock import patch

    from tests.pg_test_support import isolated_harness_schema
    from tests.test_r3_supported_agent_run import FixedClock, completed, contract, needs_input
    from ordivon_harness.agent_run import HarnessAgentRun
    from ordivon_harness.ordivon.model import ScriptedTurnAdapter

    with isolated_harness_schema() as (dsn, schema):
        original = contract("r17-contradictory-usage-reopen")
        bounded = replace(original, budget={**original.budget, "maxTotalTokens": 50})
        turn = replace(
            needs_input("model-call:r17-contradictory-before-reopen"),
            usage={"total_tokens": 0, "input_tokens": 90, "output_tokens": 60},
        )
        clock = FixedClock()
        old_run = HarnessAgentRun.create(
            dsn, schema, bounded, lambda _: ScriptedTurnAdapter((turn,)),
            clock_ms=clock, monotonic_ms=clock,
        )
        # Reproduce a prior-version PAUSED snapshot with the actual PG writer.
        with patch("ordivon_harness.ordivon.loop._usage_total_tokens", return_value=0):
            paused = old_run.run(({"role": "user", "content": "old budget"},))
        assert paused.paused

        resume_adapter = ScriptedTurnAdapter(
            (completed("model-call:r17-must-not-dispatch"),)
        )
        new_run = HarnessAgentRun.open(
            dsn, schema, bounded.harness_run_id, lambda _: resume_adapter,
            clock_ms=clock, monotonic_ms=clock,
        )
        resumed = new_run.resume(
            additional_messages=({"role": "user", "content": "resume"},)
        )
        assert resumed.loop_result.stop_code.value == "budget_exhausted"
        assert resume_adapter.requests == []
        assert new_run.doctor()["healthy"] is True
