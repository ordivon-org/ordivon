"""Canonical evidence accepts JSON values, never implicit Python coercions."""

import hashlib
import json
from enum import Enum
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


def test_finite_json_digest_matches_canonical_byte_oracle():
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


_JSON_TEXT = st.text(alphabet=st.characters(exclude_categories=("Cs",)))
_JSON_TREE = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-(2**63), max_value=2**63 - 1),
        st.floats(allow_nan=False, allow_infinity=False),
        _JSON_TEXT,
    ),
    lambda child: st.one_of(
        st.lists(child, max_size=4),
        st.dictionaries(_JSON_TEXT, child, max_size=4),
    ),
    max_leaves=12,
)


class ContainerKind(Enum):
    ARRAY = 0
    OBJECT = 1


@st.composite
def _back_edge_context(draw) -> tuple[list[ContainerKind], int]:
    context = draw(st.lists(st.sampled_from(tuple(ContainerKind)), max_size=8))
    return context, draw(st.integers(min_value=0, max_value=len(context)))


def _assert_alias_and_cycle_contract(
    item: dict | list, copies: int, context: list[ContainerKind], back_edge: int
) -> None:
    shared = [item] * copies
    cycle: list = []
    nodes = [cycle]
    for kind in context:
        next_node: list = []
        nodes[-1].append({"context": next_node} if kind is ContainerKind.OBJECT else next_node)
        nodes.append(next_node)
    nodes[-1].append(nodes[back_edge])

    wire = json.dumps(
        shared, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    assert canonical_digest(shared) == "sha256:" + hashlib.sha256(wire).hexdigest()
    assert canonical_digest(shared) == canonical_digest(json.loads(wire))
    with pytest.raises(CircuitContractError):
        canonical_digest(cycle)


@settings(max_examples=80, deadline=None, derandomize=True, database=None)
@given(
    item=st.one_of(
        st.lists(_JSON_TREE, max_size=4), st.dictionaries(_JSON_TEXT, _JSON_TREE, max_size=4)
    ),
    copies=st.integers(min_value=2, max_value=5),
    path=_back_edge_context(),
)
@example(item={"key": [1, True, None]}, copies=2, path=([], 0))
def test_json_graph_distinguishes_shared_projection_from_back_edges(
    item: dict | list, copies: int, path: tuple[list[ContainerKind], int]
) -> None:
    context, back_edge = path
    _assert_alias_and_cycle_contract(item, copies, context, back_edge)
