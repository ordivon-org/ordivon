"""Canonical evidence accepts JSON values, never implicit Python coercions."""

import hashlib
import json
from itertools import product

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ordivon_composition import CircuitContractError, canonical_digest


@settings(max_examples=40, deadline=None)
@given(path=st.lists(st.booleans(), max_size=12))
@example(path=[])
@example(path=[True, False, True, False])
def test_non_json_representations_are_refused(path):
    # Preserve every original counterexample, then generate arbitrary mixed
    # object/array contexts. Invalid representation is closed under embedding.
    for value in (
        {1: "x"},
        {"e": {True: "yes"}},
        {"e": (1, 2)},
        {None: "null"},
        {1.5: "float"},
        {"e": [0, {3: "nested"}]},
        {"e": {1, 2}},
        {1: "x", "1": "y"},
    ):
        for object_context in path:
            value = {"context": value} if object_context else [None, value]
        with pytest.raises(CircuitContractError):
            canonical_digest(value)


def test_cycles_have_typed_refusal():
    cycle = []
    cycle.append(cycle)
    with pytest.raises(CircuitContractError):
        canonical_digest(cycle)


def test_valid_json_digest_preserves_exact_legacy_bytes():
    atoms = (None, False, True, 0, 1, -3, 0.1, -0.0, "汉字", "🚀", "1", "")
    values = [*atoms]
    for a, b in product(atoms, repeat=2):
        values += [[a, b], {"z": a, "a": b}, {"nested": [{"x": a}, b]}]
    for value in values:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        assert canonical_digest(value) == "sha256:" + hashlib.sha256(encoded).hexdigest()
        assert canonical_digest(json.loads(encoded)) == canonical_digest(value)


def test_shared_but_acyclic_containers_remain_valid():
    item = {"key": [1, True, None]}
    assert canonical_digest([item, item]) == canonical_digest(
        [{"key": [1, True, None]}, {"key": [1, True, None]}]
    )
