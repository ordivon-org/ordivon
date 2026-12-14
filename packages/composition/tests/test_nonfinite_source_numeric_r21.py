"""R2.1 representation admission: a JSON number must stay finite after decoding.

The existing four object consumers share one source parser; task-local proof
arrays use the same numeric admission predicate. This protects the source
representation boundary, not actual installed effects or mathematical proof.
"""

from __future__ import annotations

import math
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError, canonical_digest
from ordivon_composition.cognitive_circuit_r1 import _load_json as circuit_load
from ordivon_composition.interface_contract_r2 import _load_json as interface_load
from ordivon_composition.successor_contract_r1 import _load_json as successor_load
from ordivon_composition.verification_obligation_r1 import (
    _load_json as obligation_load,
)
from ordivon_composition.verification_obligation_r1 import (
    _load_task_local_json_list,
)

READERS = [
    *[
        (
            read,
            '{"contract":{"evidence":{"weight":%s}}}',
            lambda value: value["contract"]["evidence"]["weight"],
        )
        for read in (circuit_load, interface_load, successor_load, obligation_load)
    ],
    (
        _load_task_local_json_list,
        '[{"claim":{"weight":%s}}]',
        lambda value: value[0]["claim"]["weight"],
    ),
]


@pytest.mark.parametrize("read,wrapper,project", READERS)
@pytest.mark.parametrize(
    "lexeme,diagnostic",
    [
        ("1e309", "non-finite JSON number"),
        ("-1e309", "non-finite JSON number"),
        ("1e-324", "lossy JSON numeric evidence"),
        ("-1e-400", "lossy JSON numeric evidence"),
        ("0.10000000000000001", "lossy JSON numeric evidence"),
        ("9007199254740993.0", "lossy JSON numeric evidence"),
        ("1.0000000000000001", "lossy JSON numeric evidence"),
        ("9" * 4301, "JSON integer exceeds evidence digit bound"),
        ("-" + "9" * 4301, "JSON integer exceeds evidence digit bound"),
        (r'"\ud800"', "invalid Unicode scalar"),
        (r'"\udfff"', "invalid Unicode scalar"),
    ],
)
def test_all_evidence_consumers_refuse_nonrepresentable_values(
    tmp_path: Path, read, wrapper, project, lexeme, diagnostic
) -> None:
    source = tmp_path / "evidence.json"
    source.write_text(wrapper % lexeme, encoding="utf-8")
    with pytest.raises(CircuitContractError, match=diagnostic):
        read(source)


@pytest.mark.parametrize("read,wrapper,project", READERS)
def test_all_shared_evidence_inputs_reject_non_utf8_bytes(
    tmp_path: Path, read, wrapper, project
) -> None:
    source = tmp_path / "bytes.json"
    source.write_bytes(wrapper.encode("utf-8") % b'"\xff"')
    with pytest.raises(CircuitContractError, match="invalid UTF-8"):
        read(source)


@pytest.mark.parametrize("read,wrapper,project", READERS)
@pytest.mark.parametrize(
    "lexeme",
    ("0.0", "-0.0", "0.1", "9007199254740992.0", "1.0", "1e0", "1.000", "0.10", "1e308"),
)
def test_equivalent_numeric_lexemes_preserve_float_and_digest(
    tmp_path: Path, read, wrapper, project, lexeme
) -> None:
    source = tmp_path / "numeric.json"
    source.write_text(wrapper % lexeme, encoding="utf-8")
    actual = read(source)
    value = project(actual)
    assert isinstance(value, float) and math.isfinite(value)
    assert Decimal(str(value)) == Decimal(lexeme)
    source.write_text(wrapper % repr(float(lexeme)), encoding="utf-8")
    assert canonical_digest(read(source)) == canonical_digest(actual)


def test_finite_numeric_input_remains_accepted(tmp_path: Path) -> None:
    # Preserve the independent original multi-field witness, not just each scalar.
    source = tmp_path / "contract.json"
    source.write_text('{"value":1e308,"zero":-0.0}', encoding="utf-8")
    actual = circuit_load(source)
    assert math.isfinite(actual["value"]) and actual["value"] > 0
    assert actual["zero"] == 0
    source.write_text('[{"value":1e308,"zero":-0.0}]', encoding="utf-8")
    array = _load_task_local_json_list(source)
    assert math.isfinite(array[0]["value"])


@pytest.mark.parametrize("read,wrapper,project", READERS)
@settings(max_examples=48, deadline=None, derandomize=True, database=None)
@given(
    coefficient=st.integers(min_value=-999999, max_value=999999),
    exponent=st.integers(min_value=-10, max_value=10),
)
@example(coefficient=-15, exponent=-1)
def test_numeric_representation_law(read, wrapper, project, coefficient, exponent):
    # Independent exact decimal oracle over a finite, representable domain.
    expected = Decimal(coefficient).scaleb(exponent)
    with TemporaryDirectory() as directory:
        source = Path(directory) / "number.json"
        source.write_text(wrapper % f"{coefficient}e{exponent}", encoding="utf-8")
        observed = read(source)
        assert Decimal(str(project(observed))) == expected
        source.write_text(wrapper % f"{expected:.11f}", encoding="utf-8")
        assert canonical_digest(read(source)) == canonical_digest(observed)


@pytest.mark.parametrize(
    "module,args",
    [
        ("ordivon_composition.verification_obligation_r1", ["compile-obligations"]),
        ("ordivon_composition.cognitive_circuit_r1", ["compile"]),
    ],
)
@pytest.mark.parametrize("lossy", ("1e-324", "0.10000000000000001", "9007199254740993.0"))
def test_native_consumers_refuse_lossy_evidence_before_hash_or_proof(
    tmp_path: Path, module: str, args: list[str], lossy: str
) -> None:
    import subprocess
    import sys

    source = tmp_path / "incoming.json"
    source.write_text('{"evidence":{"weight":' + lossy + "}}", encoding="utf8")
    result = subprocess.run(
        [sys.executable, "-m", module, *args, str(source)],
        capture_output=True,
        text=True,
        check=False,
        timeout=18,
    )
    assert result.returncode != 0
    assert "lossy JSON numeric evidence" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("load", (circuit_load, interface_load, successor_load, obligation_load))
def test_shared_integer_bound_keeps_normal_semantics_and_exact_git_bytes(
    tmp_path: Path, load
) -> None:
    from ordivon_composition.cognitive_circuit_r1 import _load_json as immutable_load

    source = tmp_path / "integer.json"
    source.write_text('{"integer":' + "9" * 4300 + ',"emoji":"\\ud83e\\udde9"}', encoding="utf-8")
    value = load(source)
    assert len(str(value["integer"])) == 4300
    assert value["emoji"] == "🧩"
    # The immutable blob reader uses exactly the same input qualification.
    assert immutable_load(source, source_bytes=source.read_bytes()) == value


@pytest.mark.parametrize(
    "payload",
    [
        b'{"proof":{"value":' + b"9" * 4301 + b"}}",
        b'{"proof":{"value":"\\ud800"}}',
        b'{"proof":{"value":"\xff"}}',
    ],
)
@pytest.mark.parametrize(
    "module,args",
    [
        ("ordivon_composition.verification_obligation_r1", ["compile-obligations"]),
        ("ordivon_composition.cognitive_circuit_r1", ["compile"]),
    ],
)
def test_native_ledger_consumers_refuse_invalid_json_repr_without_traceback(
    tmp_path: Path, payload: bytes, module: str, args: list[str]
) -> None:
    import subprocess
    import sys

    source = tmp_path / "untrusted.json"
    source.write_bytes(payload)
    result = subprocess.run(
        [sys.executable, "-m", module, *args, str(source)],
        capture_output=True,
        text=True,
        check=False,
        timeout=18,
    )
    assert result.returncode != 0
    assert "failed:" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""
