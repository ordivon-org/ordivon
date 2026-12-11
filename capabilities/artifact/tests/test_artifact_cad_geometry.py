from __future__ import annotations

import json
import math
from pathlib import Path

from hypothesis import example, given, settings
from hypothesis import strategies as st

from artifact_verifiers.cad_geometry import compare_readers
from scripts import artifact_cad_step as m

CONTRACT = Path(__file__).parent / "fixtures/cad/block-through-hole-contract.json"
TOPOLOGY = ("solids", "faces", "edges")
COORDINATES = ("xmin", "ymin", "zmin", "xmax", "ymax", "zmax")
VALUES = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**63), max_value=2**63 - 1),
    st.floats(width=64),
    st.text(max_size=12),
    st.lists(st.integers(), max_size=2),
)


def fixture():
    c = json.loads(CONTRACT.read_text())
    return c, {
        "status": "PASS",
        "valid": True,
        **c["topology"],
        "bboxMm": dict(c["bboxMm"]),
        "volumeMm3": c["volumeMm3"],
    }


def within(value: object, expected: float, tolerance: float) -> bool:
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and abs(value - expected) <= tolerance
    )


@settings(max_examples=150, derandomize=True, database=None)
@given(value=VALUES)
@example(value=True)
@example(value=1.9)
@example(value="1")
@example(value=None)
def test_topology_acceptance_is_exact_integer_equality(value):
    for field in TOPOLOGY:
        c, o = fixture()
        o[field] = value
        expected = type(value) is int and value == c["topology"][field]
        assert len(m.compare(o, c, "OCCT")) == int(not expected)


@settings(max_examples=150, derandomize=True, database=None)
@given(value=VALUES)
@example(value=True)
@example(value="40.0")
@example(value=float("nan"))
@example(value=float("inf"))
@example(value=None)
def test_metric_acceptance_and_reader_agreement_share_numeric_contract(value):
    for field in (*COORDINATES, "volumeMm3"):
        c, original = fixture()
        _, changed = fixture()
        if field == "volumeMm3":
            changed[field] = value
            expected = c[field]
            tolerance = c["volumeToleranceMm3"]
        else:
            changed["bboxMm"][field] = value
            expected = c["bboxMm"][field]
            tolerance = c["geometryToleranceMm"]
        count = int(not within(value, expected, tolerance))
        assert len(m.compare(changed, c, "OCCT")) == count
        assert len(m.compare(changed, c, "FreeCAD")) == count
        assert len(compare_readers(original, changed, c)) == count
        assert len(compare_readers(changed, original, c)) == count


@settings(max_examples=150, derandomize=True, database=None)
@given(scale=st.floats(min_value=-4, max_value=4, allow_nan=False, allow_infinity=False))
@example(scale=0.0)
@example(scale=1.0)
@example(scale=-1.0)
@example(scale=2.0)
def test_tolerance_boundary_for_every_metric(scale):
    for field in (*COORDINATES, "volumeMm3"):
        c, original = fixture()
        _, changed = fixture()
        if field == "volumeMm3":
            expected = c[field]
            tolerance = c["volumeToleranceMm3"]
            value = changed[field] = expected + scale * tolerance
        else:
            expected = c["bboxMm"][field]
            tolerance = c["geometryToleranceMm"]
            value = changed["bboxMm"][field] = expected + scale * tolerance
        count = int(not within(value, expected, tolerance))
        assert len(m.compare(changed, c, "OCCT")) == count
        assert len(m.compare(changed, c, "FreeCAD")) == count
        assert len(compare_readers(original, changed, c)) == count
        assert len(compare_readers(changed, original, c)) == count


@settings(max_examples=100, derandomize=True, database=None)
@given(metadata=st.text(max_size=100), missing=st.booleans())
@example(metadata="annotation", missing=False)
@example(metadata="", missing=True)
def test_bbox_metadata_is_not_a_metric_and_missing_bbox_is_rejected(metadata, missing):
    c, original = fixture()
    assert not m.compare(original, c, "OCCT")
    assert not m.compare(original, c, "FreeCAD")
    assert not compare_readers(original, original, c)
    _, changed = fixture()
    c["bboxMm"]["note"] = metadata
    changed["bboxMm"]["note"] = metadata
    if missing:
        changed["bboxMm"] = None
    count = len(COORDINATES) if missing else 0
    assert len(m.compare(changed, c, "OCCT")) == count
    assert len(compare_readers(original, changed, c)) == count
    assert len(compare_readers(changed, original, c)) == count
