"""Executable laws of the existing metadata decoder, independent of catalog shape."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

PACKAGE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE / "src"))

from ordivon_data.metadata_json import read_metadata

TEXT = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=30)
VALUE = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(-10**12, 10**12),
              st.floats(allow_nan=False, allow_infinity=False), TEXT),
    lambda child: st.one_of(st.lists(child, max_size=5),
                            st.dictionaries(TEXT, child, max_size=5)),
    max_leaves=20,
)


@given(VALUE)
@settings(max_examples=300, derandomize=True, database=None, deadline=None)
def test_roundtrip_representation_law(value):
    for escaped in (True, False):
        raw = json.dumps(value, ensure_ascii=escaped, allow_nan=False)
        assert read_metadata(raw) == value
        assert read_metadata(raw.encode("utf-8")) == value


@given(TEXT, VALUE, VALUE, st.integers(0, 4))
@settings(max_examples=200, derandomize=True, database=None, deadline=None)
def test_duplicate_decoded_member_rejected_at_every_depth(key, first, second, depth):
    raw = ("{" + json.dumps(key, ensure_ascii=True) + ":" + json.dumps(first)
           + "," + json.dumps(key, ensure_ascii=False) + ":" + json.dumps(second) + "}")
    for _ in range(depth):
        raw = '[{"nested":' + raw + "}]"
    for payload in (raw, raw.encode("utf-8")):
        with pytest.raises(ValueError, match="duplicate JSON member"):
            read_metadata(payload)


@given(st.integers(309, 999), st.booleans(), st.integers(0, 4))
@settings(max_examples=100, derandomize=True, database=None, deadline=None)
def test_overflow_is_not_finite_metadata(exponent, negative, depth):
    raw = ("-" if negative else "") + f"1e{exponent}"
    for _ in range(depth):
        raw = '[{"nested":' + raw + "}]"
    with pytest.raises(ValueError, match="non-finite JSON number"):
        read_metadata(raw)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_nonstandard_constants_are_not_metadata(constant):
    with pytest.raises(ValueError, match="non-finite JSON number"):
        read_metadata('{"nested":[' + constant + "]}")
