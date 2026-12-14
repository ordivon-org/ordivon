"""Property and independent byte oracles for the Host RFC 8785 boundary."""

import hashlib
import json

from hypothesis import example, given, settings
from hypothesis import strategies as st

from ordivon_host_v2.canonical_json import canonical_bytes, canonical_digest


def _assert_expected(value: object, expected: bytes) -> None:
    assert canonical_bytes(value) == expected
    assert canonical_digest(value) == "sha256:" + hashlib.sha256(expected).hexdigest()


# Restrict the independent stdlib byte oracle to the domain where Python's
# Unicode key order agrees with UTF-16 and integers have exact JSON semantics.
_ASCII_KEYS = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=9)
_JSON_LEAVES = st.one_of(
    st.none(), st.booleans(), st.integers(min_value=-1_000_000, max_value=1_000_000),
    st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=20),
)
_JSON_VALUES = st.recursive(
    _JSON_LEAVES,
    lambda child: st.one_of(
        st.lists(child, max_size=5),
        st.dictionaries(_ASCII_KEYS, child, max_size=5),
    ),
    max_leaves=25,
)
_JSON_OBJECTS = st.dictionaries(_ASCII_KEYS, _JSON_VALUES, min_size=2, max_size=9)


def _reverse_object_order(value: object) -> object:
    if isinstance(value, dict):
        return {key: _reverse_object_order(child) for key, child in reversed(list(value.items()))}
    if isinstance(value, list):
        return [_reverse_object_order(child) for child in value]
    return value


@settings(max_examples=150, deadline=None)
@given(_JSON_OBJECTS)
@example(values={"b": 2, "a": 1})
@example(values={"z": [{"b": 2, "a": 1}, 0], "a": ["汉字", True, None]})
def test_canonical_json_is_invariant_under_insertion_order(values: dict[str, object]) -> None:
    # A single recursive property covers object permutation at any depth;
    # preserve array order and compare to a distinct byte oracle.
    expected = json.dumps(
        values, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    _assert_expected(values, expected)
    _assert_expected(_reverse_object_order(values), expected)


@settings(max_examples=55, deadline=None)
@given(
    bmp=st.integers(min_value=0xE000, max_value=0xFFFF),
    astral=st.integers(min_value=0x10000, max_value=0x10FFFF),
    text=st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=20),
)
@example(bmp=0xE000, astral=0x10000, text="汉字😀\n")
def test_canonical_json_orders_utf16_recursively_and_preserves_array_order(
    bmp: int, astral: int, text: str
) -> None:
    # RFC 8785 §3.2.3: an astral character starts with a UTF-16 high
    # surrogate (D800-DBFF), before this BMP range, unlike code-point order.
    # Construct the expected order directly; do not call the target encoder
    # or implement a second generic canonicalization algorithm.
    low, high = chr(bmp), chr(astral)
    value = {low: [2, 1], high: [{low: text, high: 7}, 0]}
    ordered = {high: [{high: 7, low: text}, 0], low: [2, 1]}
    expected = json.dumps(ordered, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _assert_expected(value, expected)
    _assert_expected(ordered, expected)
