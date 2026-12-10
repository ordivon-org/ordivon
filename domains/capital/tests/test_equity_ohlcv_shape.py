from itertools import product

import numpy as np
import pandas as pd
import pytest

from ordivon_capital.markets.equity_ohlcv_shape import (
    EquityOhlcvIssue,
    EquityOhlcvShapeError,
    require_ohlcv_shape_for_hilo,
)

FIELDS = ("open", "high", "low", "close", "volume")


def valid():
    return pd.DataFrame({
        "open": [705.29, 181.37],
        "high": [713.15, 182.00],
        "low": [703.79, 178.44],
        "close": [713.15, 179.58],
        "volume": [36779200, 1000000],
    }, index=["2026-05-20", "2023-06-05"])


def reject(frame, code, *, symbol="QQQ"):
    with pytest.raises(EquityOhlcvShapeError) as observed:
        require_ohlcv_shape_for_hilo(frame, symbol=symbol)
    assert observed.value.code is code


def assert_admitted(frame):
    before = frame.copy(deep=True)
    report = require_ohlcv_shape_for_hilo(frame, symbol="QQQ")
    assert report["rows"] == len(frame)
    assert report["standing"] == "STRUCTURALLY_COHERENT_OHLCV_SOURCE_UNATTESTED"
    assert not any(report[key] for key in (
        "priceIssuerAdjustmentVerified", "issuerHistoricalPITVerified",
        "externalDataRightsVerified", "capitalAuthority",
    ))
    pd.testing.assert_frame_equal(before, frame)
    return report


def test_finite_market_interval_model_and_scale_invariance():
    # Independent interval oracle, not a transcription of the vector predicate.
    # Domain includes negative, zero, equal and differently ordered prices.
    for o, h, lo, c, v in product((-1, 0, 1, 2), repeat=5):
        frame = pd.DataFrame([(o, h, lo, c, v)], columns=FIELDS)
        valid_interval = (
            min(o, h, lo, c) > 0
            and (lo, h) == (min(o, h, lo, c), max(o, h, lo, c))
            and v >= 0
        )
        scaled = frame * 3
        if valid_interval:
            assert assert_admitted(frame) == assert_admitted(scaled)
        else:
            reject(frame, EquityOhlcvIssue.BOUNDS)
            reject(scaled, EquityOhlcvIssue.BOUNDS)


def test_typed_primitive_and_frame_constraints():
    for field, value in product(
        FIELDS, (True, np.bool_(False), float("nan"), float("inf"), "not-a-number"),
    ):
        # The error identity is independent of message wording.
        frame = valid()
        frame[field] = frame[field].astype(object)
        frame.at[frame.index[0], field] = value
        expected = (
            EquityOhlcvIssue.BOOLEAN if isinstance(value, (bool, np.bool_))
            else EquityOhlcvIssue.NONNUMERIC if isinstance(value, str)
            else EquityOhlcvIssue.NONFINITE
        )
        reject(frame, expected)
    for field in FIELDS:
        reject(valid().drop(columns=field), EquityOhlcvIssue.COLUMNS)
        reject(pd.concat([valid(), valid()[[field]]], axis=1), EquityOhlcvIssue.COLUMNS)
    for source in ({}, pd.DataFrame()):
        reject(source, EquityOhlcvIssue.FRAME)
    for symbol in ("", "a" * 33, None):
        reject(valid(), EquityOhlcvIssue.INSTRUMENT, symbol=symbol)


def test_historical_vendor_counterexamples_are_current_semantic_witnesses():
    assert_admitted(valid())
    for column, row, value, code in (
        ("high", 0, 713.13, EquityOhlcvIssue.BOUNDS),
        ("high", 1, 180.82, EquityOhlcvIssue.BOUNDS),
        ("low", 0, 705.30, EquityOhlcvIssue.BOUNDS),
        ("volume", 0, -1, EquityOhlcvIssue.BOUNDS),
        ("open", 0, 0, EquityOhlcvIssue.BOUNDS),
        ("close", 0, float("nan"), EquityOhlcvIssue.NONFINITE),
        ("high", 0, "not-a-number", EquityOhlcvIssue.NONNUMERIC),
    ):
        frame = valid()
        frame[column] = frame[column].astype(object)
        frame.at[frame.index[row], column] = value
        reject(frame, code)
