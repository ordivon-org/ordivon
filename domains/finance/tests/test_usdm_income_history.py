"""Exercise USD-M income coverage and its committed readback without venue traffic."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ordivon_capital.applications.binance_usdm_gateway import BinanceGateway
from ordivon_capital.applications.usdm_session import Session
from ordivon_capital.trading.usdm_protocol import Snapshot

NOW = 1800000000000
HIGH_ID = 2**53 + 1


def income(tid, timestamp, *, amount="1", kind="TRANSFER", symbol="", asset="USDT"):
    return {
        "tran_id": tid, "time": timestamp, "income": amount, "income_type": kind,
        "symbol": symbol, "trade_id": "", "asset": asset, "info": "",
    }


class CappedSdk:
    def __init__(self, rows, *, always_capped=False):
        self.rows = rows
        self.windows = []
        self.always_capped = always_capped

    def get_income_history(self, *, income_type, start_time, end_time, limit, recv_window, **legacy):
        # The venue can ignore an obsolete page argument. This fake only honors
        # the published bounded, inclusive time range.
        self.windows.append((income_type, start_time, end_time, limit, legacy))
        rows = [
            r for r in self.rows if r["income_type"] == income_type and start_time <= r["time"] <= end_time
        ]
        if self.always_capped:
            rows = [income(i, start_time) for i in range(1, limit + 1)]
        return SimpleNamespace(status=200, data=lambda: rows[:limit])


class OfflineObserver(BinanceGateway):
    def __init__(self, rows=(), **options):
        self.api = CappedSdk(rows, **options)
        self.ts = time.time_ns() // 1000000
        self.cash = "100"
        self.marks = {}
        self.available = 0

    def snapshot(self):
        return Snapshot(self.ts, self.cash, {}, set())

    def history(self, start, end):
        return []

    def clock_ok(self):
        return True


def test_saturated_range_splits_without_widening_or_skipping_the_closed_bounds():
    rows = [income(HIGH_ID + i, NOW + i % 2) for i in range(1001)]
    rows.append(income(HIGH_ID + 1001, NOW + 2))
    gateway = OfflineObserver(rows)
    facts = gateway.capital_flows(NOW, NOW + 1)
    assert {row.tid for row in facts} == {str(HIGH_ID + i) for i in range(1001)}
    assert gateway.api.windows == [
        ("TRANSFER", NOW, NOW + 1, 1000, {}),
        ("TRANSFER", NOW, NOW, 1000, {}),
        ("TRANSFER", NOW + 1, NOW + 1, 1000, {}),
    ]


@pytest.mark.parametrize("count", [1000, 1001])
def test_single_millisecond_at_cap_stops_with_precise_nonfinancial_reason(count):
    gateway = OfflineObserver([income(i, NOW) for i in range(1, count + 1)])
    with pytest.raises(ValueError, match="INCOME_WINDOW_SATURATED"):
        gateway.capital_flows(NOW, NOW)
    assert gateway.api.windows == [("TRANSFER", NOW, NOW, 1000, {})]


def test_request_budget_remains_bounded_for_dense_millisecond_windows():
    gateway = OfflineObserver(always_capped=True)
    # Force too many saturated observations without the first singleton
    # itself being saturated: singleton responses below are complete.
    query = gateway.api.get_income_history

    def fragment(**args):
        got = query(**args)
        return SimpleNamespace(status=200, data=list) if args["start_time"] == args["end_time"] else got

    gateway.api.get_income_history = fragment
    with pytest.raises(ValueError, match="INCOME_REQUEST_LIMIT"):
        gateway.capital_flows(NOW, NOW + 255)
    assert len(gateway.api.windows) == 100


def test_duplicate_id_conflict_is_not_a_last_write_wins_merge():
    same = income(HIGH_ID, NOW, amount="1.000")
    gateway = OfflineObserver([same, income(HIGH_ID, NOW), income(HIGH_ID + 1, NOW)])
    assert [(r.tid, r.amount) for r in gateway.capital_flows(NOW, NOW)] == [
        (str(HIGH_ID), "1"), (str(HIGH_ID + 1), "1"),
    ]
    gateway.api.rows.append(income(HIGH_ID, NOW, amount="2"))
    with pytest.raises(ValueError, match="INCOME_ID_CONFLICT"):
        gateway.capital_flows(NOW, NOW)


def test_pg_and_real_status_do_not_publish_a_partial_transfer_window(disposable_pg_dsn):
    venue = OfflineObserver()
    root = Path(__file__).resolve().parents[1]
    entry = root / "tools/usdm_account_session.py"
    env = {
        **os.environ,
        "ORDIVON_CAPITAL_USDM_PG_DSN": disposable_pg_dsn,
        "PYTHONPATH": str(root / "src"),
    }
    with Session(disposable_pg_dsn, "binance-primary", venue) as session:
        assert session.recover()["phase"] == "READY"
        before = venue.ts
        venue.ts += 2
        venue.cash = "101"
        venue.api.rows = [income(HIGH_ID, before + 1)] + [
            income(i, before + 2) for i in range(1, 1002)
        ]
        with pytest.raises(ValueError, match="INCOME_WINDOW_SATURATED"):
            session.recover(idle_refresh=True)
        status = json.loads(subprocess.check_output([sys.executable, entry, "--status"], env=env))
        assert status["phase"] == "RECONCILE"
        assert status["cursorMs"] == before and status["reinvestableMinor"] is None
        assert status["capitalFlowMinor"] == 0
        assert status["lastIncomeFailure"] == {
            "reason": "INCOME_WINDOW_SATURATED", "kind": "TRANSFER",
            "startMs": before + 2, "endMs": before + 2,
        }
        assert session.db.execute("SELECT count(*) FROM ordivon_capital.usdm_facts").fetchone() == (0,)

        venue.api.rows = [income(HIGH_ID, before + 1)] * 2
        assert session.recover(idle_refresh=True)["cursor_ms"] == venue.ts
        recovered = json.loads(subprocess.check_output([sys.executable, entry, "--status"], env=env))
        assert recovered["phase"] == "READY"
        assert recovered.get("lastIncomeFailure") is None
        assert recovered["capitalFlowMinor"] == 100_000_000

        venue.ts += 1
        venue.api.rows = [income(HIGH_ID, before + 1, amount="2")]
        with pytest.raises(ValueError, match="INCOME_ID_CONFLICT"):
            session.recover(idle_refresh=True)
        disputed = json.loads(subprocess.check_output([sys.executable, entry, "--status"], env=env))
        assert disputed["cursorMs"] == recovered["cursorMs"]
        assert disputed["lastIncomeFailure"]["reason"] == "INCOME_ID_CONFLICT"
        assert disputed["capitalFlowMinor"] == 100_000_000


def test_pg_identity_is_scoped_by_income_type_not_funding_symbol(disposable_pg_dsn):
    venue = OfflineObserver()
    with Session(disposable_pg_dsn, "binance-primary", venue) as session:
        assert session.recover()["phase"] == "READY"
        before = venue.ts
        venue.ts += 2
        venue.api.rows = [
            income(HIGH_ID, before + 1, kind="FUNDING_FEE", symbol="QQQUSDT", amount="-1"),
            income(HIGH_ID, before + 2, amount="1"),
        ]
        assert session.recover()["phase"] == "READY"
        venue.api.rows[0]["symbol"] = "SPYUSDT"
        venue.ts += 1
        venue.cash = "99"
        with pytest.raises(ValueError, match="INCOME_ID_CONFLICT"):
            session.recover()
        assert session.db.execute("SELECT count(*) FROM ordivon_capital.usdm_facts").fetchone() == (2,)


@pytest.mark.parametrize("tid", [-2**63, -1, 0, 2**63 - 1])
def test_income_identity_is_the_exact_signed_int64(tid):
    venue = OfflineObserver([
        income(tid, NOW),
        income(tid, NOW, kind="FUNDING_FEE", symbol="QQQUSDT"),
    ])
    assert [r.tid for r in venue.capital_flows(NOW, NOW)] == [str(tid)]
    assert [r.tid for r in venue.funding(NOW, NOW)] == [str(tid)]


@pytest.mark.parametrize("tid", [-2**63 - 1, 2**63, float(2**53), True])
def test_income_never_reinterprets_a_lossy_or_non_int64_identity(tid):
    with pytest.raises(ValueError, match="INCOME_INVALID_RESPONSE"):
        OfflineObserver([income(tid, NOW)]).capital_flows(NOW, NOW)


def test_same_scope_rejects_second_owner_before_any_alternate_funding_symbol_is_read(disposable_pg_dsn):
    from concurrent.futures import ThreadPoolExecutor

    first, second = OfflineObserver(), OfflineObserver()
    with Session(disposable_pg_dsn, "binance-primary", first) as session:
        assert session.recover()["phase"] == "READY"
        first.ts += 1
        first.cash = "99"
        first.api.rows = [income(HIGH_ID, first.ts, kind="FUNDING_FEE", symbol="QQQUSDT", amount="-1")]
        assert session.recover()["phase"] == "READY"
        second.ts, second.cash = first.ts, first.cash
        second.api.rows = [income(HIGH_ID, first.ts, kind="FUNDING_FEE", symbol="SPYUSDT", amount="-1")]

        def competing_owner():
            with Session(disposable_pg_dsn, "binance-primary", second) as opened:
                opened.recover()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(ValueError, match="session already owned"):
                pool.submit(competing_owner).result(timeout=10)
        assert second.api.windows == []
        assert session.db.execute("SELECT count(*) FROM ordivon_capital.usdm_facts").fetchone() == (1,)

    with Session(disposable_pg_dsn, "binance-primary", second) as replacement:
        with pytest.raises(ValueError, match="INCOME_ID_CONFLICT"):
            replacement.recover()
        assert replacement.db.execute("SELECT count(*) FROM ordivon_capital.usdm_facts").fetchone() == (1,)
