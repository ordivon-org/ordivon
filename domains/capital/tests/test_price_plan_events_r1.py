from __future__ import annotations

import pytest

from ordivon_capital.markets.market_sensors import MarketSensorError, detect_price_plan_event

FOUR_HOURS = 14_400_000


def _bar(open_time: int, close: str, high: str = "110", low: str = "90") -> dict:
    return {
        "openTime": open_time,
        "closeTime": open_time + FOUR_HOURS - 1,
        "close": close,
        "high": high,
        "low": low,
        "symbol": "SOXLUSDT",
        "interval": "4h",
    }


def _plan(direction: str = "ABOVE", level: str = "100") -> dict:
    return {
        "planId": "review-breakout-01",
        "symbol": "SOXLUSDT",
        "interval": "4h",
        "direction": direction,
        "level": level,
        "action": "WAKE_REVIEW",
        "maxAgeMs": 600_000,
    }


def test_closed_kline_crossing_emits_one_deterministic_review_only_event():
    prior = _bar(0, "99", high="101")
    current = _bar(FOUR_HOURS, "101")
    at_ms = 2 * FOUR_HOURS + 1
    first = detect_price_plan_event(_plan(), [prior, current], observed_at_ms=at_ms)
    second = detect_price_plan_event(_plan(), [prior, current], observed_at_ms=at_ms)
    assert first == second
    assert first["standing"] == "WAKE_REVIEW"
    assert first["eventId"].startswith("sha256:")
    assert first["planDigest"].startswith("sha256:")
    assert first["triggerCloseTimeMs"] == current["closeTime"]
    assert first["effectAllowed"] is False
    assert first["action"] == "WAKE_REVIEW"


def test_wick_touch_does_not_wake_without_closed_crossing():
    result = detect_price_plan_event(
        _plan(), [_bar(0, "99"), _bar(FOUR_HOURS, "99.50", high="108")],
        observed_at_ms=2 * FOUR_HOURS,
    )
    assert result["standing"] == "NO_EVENT"
    assert result["eventId"] is None


def test_downward_closed_crossing_is_symmetric():
    result = detect_price_plan_event(
        _plan("BELOW"), [_bar(0, "101"), _bar(FOUR_HOURS, "99")],
        observed_at_ms=2 * FOUR_HOURS,
    )
    assert result["standing"] == "WAKE_REVIEW"


def test_same_side_no_repeat_on_following_candle():
    result = detect_price_plan_event(
        _plan(), [_bar(0, "101"), _bar(FOUR_HOURS, "103")],
        observed_at_ms=2 * FOUR_HOURS,
    )
    assert result["standing"] == "NO_EVENT"


def test_incomplete_candle_is_never_treated_as_confirmed():
    with pytest.raises(MarketSensorError, match="not closed"):
        detect_price_plan_event(
            _plan(), [_bar(0, "99"), _bar(FOUR_HOURS, "101")],
            observed_at_ms=2 * FOUR_HOURS - 2,
        )


def test_stale_and_noncontiguous_candles_fail_closed():
    with pytest.raises(MarketSensorError, match="stale"):
        detect_price_plan_event(
            _plan(), [_bar(0, "99"), _bar(FOUR_HOURS, "101")],
            observed_at_ms=2 * FOUR_HOURS + 700_000,
        )
    with pytest.raises(MarketSensorError, match="adjacent"):
        detect_price_plan_event(
            _plan(), [_bar(0, "99"), _bar(2 * FOUR_HOURS, "101")],
            observed_at_ms=3 * FOUR_HOURS,
        )


@pytest.mark.parametrize("action", ["ORDER_CREATE", "ORDER_CANCEL", "TRADE", "WITHDRAW"])
def test_live_effects_rejected_at_plan_admission(action: str):
    bad = {**_plan(), "action": action}
    with pytest.raises(MarketSensorError, match="WAKE_REVIEW"):
        detect_price_plan_event(bad, [_bar(0, "99"), _bar(FOUR_HOURS, "101")],
                                observed_at_ms=2 * FOUR_HOURS)


def test_plan_revision_changes_event_identity():
    candles = [_bar(0, "99"), _bar(FOUR_HOURS, "101")]
    a = detect_price_plan_event(_plan(level="100"), candles, observed_at_ms=2 * FOUR_HOURS)
    b = detect_price_plan_event(_plan(level="100.5"), candles, observed_at_ms=2 * FOUR_HOURS)
    assert a["planDigest"] != b["planDigest"]
    assert a["eventId"] != b["eventId"]


def test_bad_or_mismatched_source_data_rejected():
    rows = [_bar(0, "99"), _bar(FOUR_HOURS, "101")]
    for damaged in [
        [{**rows[0], "symbol": "BTCUSDT"}, rows[1]],
        [rows[0], {**rows[1], "close": "NaN"}],
        [rows[0], {**rows[1], "interval": "1d"}],
        [rows[0], {**rows[1], "closeTime": rows[1]["closeTime"] + 1}],
    ]:
        with pytest.raises(MarketSensorError):
            detect_price_plan_event(_plan(), damaged, observed_at_ms=2 * FOUR_HOURS)

from ordivon_capital.markets.market_sensors import normalize_binance_usdm_klines


def _raw_bar(open_at: int, close: str = "99") -> list:
    return [
        open_at, "98", "110", "90", close, "0",
        open_at + FOUR_HOURS - 1, "0", 0, "0", "0", "0",
    ]


def test_binance_kline_normalizer_discards_unclosed_latest_bar():
    rows = [
        _raw_bar(0, "98"),
        _raw_bar(FOUR_HOURS, "99"),
        _raw_bar(2 * FOUR_HOURS, "101"),
    ]
    at = 2 * FOUR_HOURS + 10
    normalized = normalize_binance_usdm_klines(
        rows, symbol="SOXLUSDT", interval="4h", observed_at_ms=at
    )
    assert len(normalized) == 2
    assert [r["close"] for r in normalized] == ["98", "99"]
    assert normalized[1]["openTime"] == FOUR_HOURS


def test_kline_normalizer_rejects_source_gap_or_out_of_order():
    with pytest.raises(MarketSensorError):
        normalize_binance_usdm_klines(
            [_raw_bar(0), _raw_bar(FOUR_HOURS), _raw_bar(3 * FOUR_HOURS)],
            symbol="SOXLUSDT", interval="4h", observed_at_ms=3 * FOUR_HOURS + 2
        )
    with pytest.raises(MarketSensorError):
        normalize_binance_usdm_klines(
            [_raw_bar(FOUR_HOURS), _raw_bar(0)],
            symbol="SOXLUSDT", interval="4h", observed_at_ms=2 * FOUR_HOURS + 2
        )

def test_price_plan_cli_is_read_only_and_accepts_offline_kline_fixtures(tmp_path):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    plan_path = tmp_path / "plan.json"
    rows_path = tmp_path / "rows.json"
    plan_path.write_text(json.dumps(_plan()))
    rows_path.write_text(json.dumps([
        _raw_bar(0, "99"),
        _raw_bar(FOUR_HOURS, "101"),
        _raw_bar(2 * FOUR_HOURS, "100"),
    ]))
    process = subprocess.run(
        [sys.executable, str(root / "scripts/check-binance-usdm-price-plan-r1"),
         "--plan", str(plan_path), "--fixture-rows", str(rows_path),
         "--now-ms", str(2 * FOUR_HOURS + 1000)],
        cwd=root, env={**os.environ, "PYTHONPATH": str(root / "src")},
        capture_output=True, text=True,
    )
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)
    assert result["standing"] == "WAKE_REVIEW"
    assert result["sourceClass"] == "OFFLINE_FIXTURE"
    assert result["effectAllowed"] is False
    assert result["orderSubmissionAttempted"] is False


def test_event_carries_immutable_original_age_limit_for_downstream_wake():
    event = detect_price_plan_event(_plan(), [_bar(0,"99"),_bar(FOUR_HOURS,"101")], observed_at_ms=2*FOUR_HOURS)
    assert event["maxAgeMs"] == 600_000
    assert event["kind"] == "ordivon.capital.markets.closed-price-plan-event"


def test_bool_is_not_a_valid_plan_age_or_timestamp():
    bars = [_bar(0, "99"), _bar(FOUR_HOURS, "101")]
    with pytest.raises(MarketSensorError):
        detect_price_plan_event({**_plan(), "maxAgeMs": True}, bars, observed_at_ms=2*FOUR_HOURS)
    with pytest.raises(MarketSensorError):
        detect_price_plan_event(_plan(), bars, observed_at_ms=True)
