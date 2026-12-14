"""The same source cannot encode two conflicting meanings for one LEGO key."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ordivon_composition.cognitive_circuit_r1 import (
    CircuitContractError,
    canonical_digest,
)
from ordivon_composition.cognitive_circuit_r1 import (
    _load_json as circuit_load,
)
from ordivon_composition.interface_contract_r2 import _load_json as interface_load
from ordivon_composition.successor_contract_r1 import _load_json as successor_load
from ordivon_composition.verification_obligation_r1 import _load_json as verifier_load


@pytest.mark.parametrize(
    "load",
    [circuit_load, interface_load, verifier_load, successor_load],
)
@settings(max_examples=80, deadline=None, derandomize=True, database=None)
@given(
    key=st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=20),
    first=st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=20)),
    second=st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=20)),
    wrappers=st.lists(st.booleans(), max_size=5),
)
@example(key="standing", first="UNKNOWN", second="SATISFIED", wrappers=[False])
@example(key="汉🚀", first=1, second=1, wrappers=[True, False])
def test_source_bound_lego_contract_rejects_ambiguous_nested_json_object(
    load, key, first, second, wrappers
) -> None:
    """Equivalent JSON key spellings must denote one binding at every depth."""
    literal_key = json.dumps(key, ensure_ascii=False)
    escaped_key = json.dumps(key, ensure_ascii=True)
    first_wire, second_wire = json.dumps(first), json.dumps(second)
    sibling_key = json.dumps("a" if key != "a" else "b")
    valid = "{" + literal_key + ":" + first_wire + "," + sibling_key + ":" + second_wire + "}"
    duplicate = valid[:-1] + "," + escaped_key + ":" + second_wire + "}"
    for as_array in wrappers:
        if as_array:
            valid, duplicate = "[" + valid + "]", "[" + duplicate + "]"
        else:
            valid, duplicate = '{"nested":' + valid + "}", '{"nested":' + duplicate + "}"
    # The four existing contract consumers require a JSON object root.
    valid, duplicate = '{"root":' + valid + "}", '{"root":' + duplicate + "}"
    expected = json.loads(valid)
    equivalent = json.dumps(expected, ensure_ascii=True, sort_keys=True)
    with TemporaryDirectory() as directory:
        source = Path(directory) / "contract.json"
        source.write_text(valid, encoding="utf-8")
        actual = load(source)
        assert actual == expected
        source.write_text(equivalent, encoding="utf-8")
        assert canonical_digest(load(source)) == canonical_digest(actual)
        source.write_text(duplicate, encoding="utf-8")
        with pytest.raises(CircuitContractError, match="duplicate JSON key"):
            load(source)


@pytest.mark.parametrize(
    "load",
    [circuit_load, interface_load, verifier_load, successor_load],
)
def test_source_bound_lego_contract_rejects_non_json_numeric_constants(
    tmp_path: Path,
    load,
) -> None:
    """NaN is not an RFC-8259 JSON value and cannot be a proof-bearing SourceCut."""
    source = tmp_path / "contract.json"
    source.write_text('{"owner":"Runtime","evidence":NaN}', encoding="utf-8")
    with pytest.raises(CircuitContractError, match="invalid JSON constant.*NaN"):
        load(source)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_in_memory_lego_evidence_digest_rejects_non_json_values(value: float) -> None:
    """Caller-made representations cannot bypass source JSON constraints."""
    with pytest.raises(CircuitContractError, match="non-JSON numeric"):
        canonical_digest({"evidence": {"weight": value}})
