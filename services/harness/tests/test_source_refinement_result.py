"""The source gate accepts proof states, not incidental report formatting."""
from __future__ import annotations

import pytest

pytest.importorskip("crosshair")
from check_source_refinement import verify_source  # noqa: E402


def identity(value: int) -> int:
    """post: __return__ == value"""
    return value


def additional_obligations(value: int) -> int:
    """
    post: __return__ == value
    post: __return__ - value == 0
    post: __return__ + 1 > value
    """
    return value


def incorrect(value: int) -> int:
    """post: __return__ == value"""
    return value + 1


def mixed_obligations(value: int) -> int:
    """
    post: __return__ > value
    post: __return__ == value
    """
    return value + 1


def no_contract(value: int) -> int:
    return value


def test_source_refinement_accepts_all_confirmed_without_fixed_count():
    assert verify_source(identity)
    assert verify_source(additional_obligations)


def test_source_refinement_rejects_counterexample_and_empty_obligations():
    assert not verify_source(incorrect)
    assert not verify_source(mixed_obligations)
    assert not verify_source(no_contract)
