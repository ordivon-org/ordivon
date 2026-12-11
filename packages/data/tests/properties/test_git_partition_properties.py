"""Generated partition laws and an independent contiguous-cut optimum oracle."""

from __future__ import annotations

import sys
from itertools import accumulate, pairwise
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import example, given, settings, strategies as st

PACKAGE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE / "src"))

from ordivon_data.git_identity import partition_object_batches


@st.composite
def partition_inputs(draw):
    budget = draw(st.integers(min_value=3, max_value=128))
    frames = st.binary(min_size=1, max_size=min(12, budget - 2)).flatmap(
        lambda header: st.tuples(st.just(header), st.integers(0, budget - len(header) - 2))
    )
    headers = draw(st.lists(frames, max_size=25))
    return budget, headers


def partition(budget, headers):
    with patch("ordivon_data.git_identity._MAX_BATCH_BYTES", budget):
        return partition_object_batches(headers)


def minimum_contiguous_batches(weights, budget):
    prefix = list(accumulate(weights, initial=0))
    costs = [0]
    for end in range(1, len(prefix)):
        costs.append(1 + min(
            costs[start] for start in range(end) if prefix[end] - prefix[start] <= budget
        ))
    return costs[-1]


@settings(max_examples=350, derandomize=True, database=None, deadline=None)
@given(case=partition_inputs(), increase=st.integers(1, 128))
@example(case=(10, []), increase=1)
@example(case=(10, [(b"abc", 5)]), increase=1)
@example(case=(10, [(b"a", 2), (b"b", 2), (b"c", 1)]), increase=1)
@example(case=(10, [(b"a", 1)]), increase=1)
def test_partition_preserves_order_bound_and_minimal_number_of_batches(case, increase):
    budget, headers = case
    chunks = partition(budget, headers)
    # Retain the prior Owner's paired one-step invalid extensions for each prefix.
    for invalid in ((b"abc", -1), (b"abc", max(0, budget - 4))):
        with pytest.raises(ValueError, match="bounded batch bytes"):
            partition(budget, [*headers, invalid])
    weights = [len(header) + size + 2 for header, size in headers]
    # Flatten is the identity on admitted sequences, not just on distinct IDs.
    assert [item for chunk in chunks for item in chunk] == headers
    assert all(chunk and sum(len(h) + n + 2 for h, n in chunk) <= budget for chunk in chunks)
    assert len(chunks) == minimum_contiguous_batches(weights, budget)
    assert all(
        sum(len(h) + n + 2 for h, n in left) + len(right[0][0]) + right[0][1] + 2
        > budget for left, right in pairwise(chunks)
    )
    # Metamorphic laws: relaxed budgets cannot require extra batches;
    # independently partitioned pieces cannot beat the global optimum.
    assert len(partition(budget + increase, headers)) <= len(chunks)
    middle = len(headers) // 2
    assert len(chunks) <= (
        len(partition(budget, headers[:middle])) + len(partition(budget, headers[middle:]))
    )


@settings(max_examples=150, derandomize=True, database=None, deadline=None)
@given(case=partition_inputs(), overflow=st.integers(1, 128), negative=st.booleans())
@example(case=(10, [(b"a", 1)]), overflow=1, negative=True)
@example(case=(10, [(b"a", 1)]), overflow=1, negative=False)
def test_partition_rejects_invalid_frame_after_any_valid_prefix(case, overflow, negative):
    budget, prefix = case
    header = b"abc"
    size = -overflow if negative else max(0, budget - len(header) - 2 + overflow)
    with pytest.raises(ValueError, match="bounded batch bytes"):
        partition(budget, [*prefix, (header, size)])
