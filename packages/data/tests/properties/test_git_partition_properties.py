"""Independent finite optimum oracle for ordered frame partitioning."""

from __future__ import annotations

import sys
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

PACKAGE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE / "src"))

from ordivon_data.git_identity import partition_object_batches


@given(
    headers=st.lists(
        st.tuples(st.binary(min_size=1, max_size=4), st.integers(0, 40)),
        max_size=25,
    ),
    budget=st.sampled_from([10, 50]),
)
@settings(max_examples=300, derandomize=True, database=None, deadline=None)
@example(headers=[], budget=10)
@example(headers=[(b"abc", 5)], budget=10)
@example(headers=[(b"a", 2), (b"b", 2), (b"c", 1)], budget=10)
@example(headers=[(b"a", 1)], budget=10)
def test_partition_preserves_order_bound_and_minimal_number_of_batches(headers, budget):
    weights = [len(header) + size + 2 for header, size in headers]
    budget = max([budget, *weights])
    with patch("ordivon_data.git_identity._MAX_BATCH_BYTES", budget):
        chunks = partition_object_batches(headers)
        for invalid in ((b"abc", -1), (b"abc", budget - 4)):
            with pytest.raises(ValueError, match="bounded batch bytes"):
                partition_object_batches([*headers, invalid])
    # Independent DP enumerates all possible preceding contiguous cuts.
    costs = [0] + [len(weights) + 1] * len(weights)
    for end in range(1, len(weights) + 1):
        for start in range(end):
            if sum(weights[start:end]) <= budget:
                costs[end] = min(costs[end], costs[start] + 1)
    assert [item for chunk in chunks for item in chunk] == headers
    assert all(
        chunk and sum(len(h) + n + 2 for h, n in chunk) <= budget for chunk in chunks
    )
    assert len(chunks) == costs[-1]
    assert all(
        sum(len(h) + n + 2 for h, n in left) + len(right[0][0]) + right[0][1] + 2
        > budget
        for left, right in pairwise(chunks)
    )
