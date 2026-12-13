import os
from decimal import Decimal as D
from uuid import uuid4

import pytest

from ordivon_capital.applications.usdm_session import Session, order_receipt
from ordivon_capital.governance.session_clock import Sample, qualify
from ordivon_capital.trading.usdm_protocol import Fill, Funding, Intent, Report, Snapshot

DSN = os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
pg = pytest.mark.skipif(not DSN, reason="disposable PG required")
START = 1800000000000
Q = "QQQUSDT"
opening = Intent(Q, "go-1", "BUY", "LONG", "0.04", "600")
closing = Intent(Q, "exit-1", "SELL", "LONG", "0.02", "610")
trade = Fill(Q, "42", "100", START + 10, "BUY", "LONG", "0.02", "600", "0.0048", "0")
exit_trade = Fill(Q, "43", "101", START + 35, "SELL", "LONG", "0.02", "610", "0.00488", "0.2")
fee = Funding(Q, "909", START + 20, "-0.0012")


class Paper:
    def __init__(self):
        self.now = START
        self.cash = "100"
        self.positions = {}
        self.reports = {}
        self.rates = []
        self.sent = []
        self.open_orders = set()
        self.clock = True
        self.cancels = []

    def snapshot(self):
        return Snapshot(self.now, self.cash, self.positions.copy(), self.open_orders.copy())

    def clock_ok(self):
        return self.clock

    def funding(self, start, end):
        return [r for r in self.rates if start <= r.ts <= end]

    def lookup(self, intent):
        return self.reports.get(intent.cid)

    def send(self, intent):
        self.sent.append(intent.cid)
        raise TimeoutError()

    def cancel(self, intent):
        self.cancels.append(intent.cid)
        raise TimeoutError()


def test_clock_bound_accounts_for_latency_staleness_and_disagreement():
    samples = [Sample("usdm", 10000, 10100, 10049), Sample("spot", 10100, 10200, 10160)]
    assert qualify(samples, 10200, True)["privateExecutionTimingAllowed"]
    for other in (
        samples[:1],
        samples * 0,
        [samples[0], samples[0]],
        samples + [Sample("bad", 10000, 13000, 11500)],
        [samples[0], Sample("spot", 10000, 10100, 10900)],
    ):
        assert not qualify(other, 13000, True)["privateExecutionTimingAllowed"]
    assert not qualify(samples, 71000, True)["privateExecutionTimingAllowed"]
    assert not qualify(samples, 10200, False)["privateExecutionTimingAllowed"]


@pg
def test_ambiguous_submit_gap_partial_duplicate_funding_close_and_replay():
    key = uuid4().hex
    venue = Paper()
    with Session(DSN, key, venue) as s:
        assert s.recover()["phase"] == "READY"
        assert s.submit(opening)["phase"] == "RECONCILE"
        assert s.recover()["phase"] == "RECONCILE"
        with pytest.raises(ValueError):
            s.submit(opening)
        assert venue.sent == ["go-1"]
        missing = order_receipt(DSN, s.scope, "go-1")
        assert missing["nextRead"] == "LOOKUP_BY_CLIENT_ID" and missing["missingQuantity"] is None
        venue.now += 12
        venue.cash = "99.9952"
        venue.positions = {(Q, "LONG"): D("0.02")}
        venue.reports["go-1"] = Report("42", "PARTIALLY_FILLED", "0.02", [trade])
        venue.open_orders = {(Q, "go-1")}
        assert s.recover()["phase"] == "OPEN"
        proof = order_receipt(DSN, s.scope, "go-1")
        assert proof["orderStatus"] == "PARTIALLY_FILLED" and proof["confirmedQuantity"] == "0.02"
        assert proof["ledgerDeltaMinor"] == -480000 and proof["nextRead"] == "CHECK_ORDER"
        assert s.cancel("go-1")["phase"] == "RECONCILE"
        assert s.recover()["phase"] == "OPEN"
        with pytest.raises(ValueError):
            s.cancel("go-1")
        assert venue.cancels == ["go-1"]
        s.disconnect()
        with pytest.raises(ValueError):
            s.submit(closing)
    venue.now += 15
    venue.cash = "99.994"
    venue.rates = [fee, fee]
    venue.reports["go-1"] = Report("42", "CANCELED", "0.02", [trade])
    venue.open_orders.clear()
    with Session(DSN, key, venue) as s:
        state = s.recover()
        assert (
            state["phase"] == "READY" and state["fills"] == 1 and state["funding_minor"] == -120000
        )
        assert state["positions"] == {"QQQUSDT:LONG": "0.02"}
        assert state["wallet_minor"] == 9999400000
        assert s.recover() == state
        with pytest.raises(ValueError):
            s.submit(Intent(Q, "over", "SELL", "LONG", "0.03", "610"))
        s.submit(closing)
        venue.now += 12
        venue.cash = "100.18912"
        venue.positions = {}
        venue.reports["exit-1"] = Report("43", "FILLED", "0.02", [exit_trade])
        end = s.recover()
        assert end["phase"] == "READY" and not end["positions"]
        assert end["wallet_minor"] == 10018912000 and end["fees_minor"] == 968000
        assert end["realized_minor"] == 20000000 and end["fills"] == 2
    with Session(DSN, key, venue) as s:
        assert s.recover() == end
        with pytest.raises(ValueError):
            s.submit(opening)
        assert venue.sent == ["go-1", "exit-1"]


@pg
def test_clock_jump_foreign_order_balance_drift_and_ownership():
    key = uuid4().hex
    v = Paper()
    with Session(DSN, key, v) as s:
        with pytest.raises(ValueError):
            with Session(DSN, key, v):
                pass
        s.recover()
        v.clock = False
        with pytest.raises(ValueError):
            s.submit(opening)
        v.clock = True
        v.open_orders = {(Q, "foreign")}
        assert s.recover()["phase"] == "RECONCILE"
        v.open_orders.clear()
        v.cash = "99"
        assert s.recover()["phase"] == "RECONCILE"
        assert not v.sent


def private_fill():
    return {
        "e": "ORDER_TRADE_UPDATE",
        "o": {
            "c": "go-1",
            "i": 42,
            "s": Q,
            "S": "BUY",
            "ps": "LONG",
            "x": "TRADE",
            "l": "0.020",
            "L": "600",
            "N": "USDT",
            "n": "0.0048",
            "rp": "0",
            "t": 100,
            "T": START + 10,
        },
    }


@pg
def test_private_event_redelivery_conflict_incomplete_rest_and_expiry():
    v = Paper()
    key = uuid4().hex
    with Session(DSN, key, v) as s:
        s.recover()
        s.submit(opening)
        for _ in range(2):
            s.observe(private_fill())
        bad = private_fill()
        bad["o"]["n"] = "0.1"
        with pytest.raises(ValueError, match="conflicting"):
            s.observe(bad)
        unconfirmed = s.recover()
        assert unconfirmed["unconfirmed"] == 1 and unconfirmed["fees_minor"] == 0
        assert unconfirmed["cursor_ms"] == START
        v.now += 20
        v.reports["go-1"] = Report("42", "EXPIRED", "0.02", [])
        with pytest.raises(ValueError, match="incomplete trade coverage"):
            s.recover()
        s.observe({"e": "listenKeyExpired"})
        with pytest.raises(ValueError):
            s.submit(closing)
    with Session(DSN, key, v) as s:
        v.reports["go-1"] = Report("42", "EXPIRED", "0.02", [trade, trade])
        v.cash = "99.9952"
        v.positions = {(Q, "LONG"): D("0.02")}
        view = s.recover()
        assert view["phase"] == "READY" and view["fills"] == 1 and view["fees_minor"] == 480000
        s.observe(private_fill())
        s.observe({"e": "ACCOUNT_UPDATE", "a": {"m": "ORDER"}})
        assert s.recover() == view
        s.db.execute(
            "UPDATE ordivon_capital.transfers SET amount=amount+1 WHERE debit_id=%s",
            (str(s.wallet),),
        )
        with pytest.raises(ValueError, match="receipt mismatch"):
            s.recover()
        with pytest.raises(ValueError):
            s.submit(closing)


@pg
def test_unowned_trade_even_when_wallet_matches_and_no_repeat_submit():
    v = Paper()
    v.history = lambda *_: []
    with Session(DSN, uuid4().hex, v, limit="1") as s:
        s.recover()
        v.history = lambda *_: [trade]
        v.now += 15
        with pytest.raises(ValueError, match="unmatched account trades"):
            s.recover()
        assert not v.sent


@pg
def test_lost_lock_stops_claim_before_any_send():
    v = Paper()
    with pytest.raises(ValueError, match="owner lost"):
        with Session(DSN, uuid4().hex, v) as s:
            s.recover()
            s.db.execute("SELECT pg_advisory_unlock_all()")
            with pytest.raises(ValueError, match="owner lost"):
                s.submit(opening)
    assert not v.sent


def test_gateway_never_grants_authority_from_stream(monkeypatch):
    from ordivon_capital.applications.binance_usdm_gateway import BinanceGateway

    g = BinanceGateway.__new__(BinanceGateway)
    g.permit = None
    g.bound = None
    monkeypatch.setattr(
        "ordivon_capital.applications.binance_usdm_gateway.live_cap", lambda _: D(0)
    )
    with pytest.raises(ValueError, match="disabled"):
        g.preflight(opening, cancel=False, limit=D(1))
    for action in (g.send, g.cancel):
        with pytest.raises(ValueError, match="authority"):
            action(opening)


def test_wall_time_step_invalidates_previously_qualified_clock(monkeypatch):
    from ordivon_capital.governance import session_clock as c

    clock = c.SessionClock()
    samples = [Sample(k, 10000, 10100, 10050) for k in ("spot", "usdm")]
    monkeypatch.setattr(c, "measure", lambda: qualify(samples, 10100, True))
    monkeypatch.setattr(c, "now", lambda: 10100)
    assert clock.refresh()
    monkeypatch.setattr(c, "now", lambda: 10500)
    assert not clock.valid()


def test_stream_renewal_rotation_and_socket_loss_invalidate_permit():
    import json
    import time
    from unittest.mock import Mock

    from ordivon_capital.applications import binance_usdm_gateway as gateway

    g = gateway.BinanceGateway.__new__(gateway.BinanceGateway)
    g.clock = Mock()
    g.clock.valid.return_value = True
    g.socket = Mock(state=gateway.State.OPEN)
    g.socket.recv.side_effect = [
        json.dumps({"data": private_fill()}),
        json.dumps({"e": "listenKeyExpired"}),
    ]
    g.api = Mock()
    g.api.keepalive_user_data_stream.return_value.status = 200
    g.renew = 0
    g.rotate = time.monotonic() + 100
    g.permit = object()
    assert g.receive(0) == private_fill() and g.permit is None
    g.api.keepalive_user_data_stream.assert_called_once()
    with pytest.raises(ConnectionError, match="expired stream"):
        g.receive(0)
    g.socket.state = gateway.State.CLOSED
    assert not g.clock_ok()
    g.rotate = 0
    with pytest.raises(ConnectionError, match="rotate"):
        g.receive(0)


@pg
def test_monitor_reconnect_replays_missed_window(monkeypatch):
    import runpy
    import time
    from contextlib import nullcontext
    from pathlib import Path
    from types import SimpleNamespace

    from ordivon_capital.applications import binance_usdm_gateway as gateway

    monitor = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "tools/usdm_account_session.py")
    )["monitor"]

    class Stream(Paper):
        def __init__(self, first):
            super().__init__()
            self.clock = SimpleNamespace(evidence={"standing": "FRESH"})
            self.first = first
            self.now += 0 if first else 100
            self.windows = []

        def clock_ok(self):
            return True

        def funding(self, start, end):
            self.windows.append((start, end))
            return []

        def stream(self):
            return nullcontext(self)

        def receive(self, timeout):
            if self.first:
                raise ConnectionError("dropped")
            time.sleep(timeout)

    a, b = Stream(True), Stream(False)
    sessions = iter([a, b])
    monkeypatch.setattr(gateway, "BinanceGateway", lambda: next(sessions))
    scope = uuid4().hex
    monkeypatch.setitem(
        monitor.__globals__,
        "Session",
        lambda dsn, account, v, limit: Session(dsn, scope, v, limit=limit),
    )
    out = monitor(DSN, 0.05, attempts=2)
    assert out["phase"] == "READY" and out["reconnects"] == 1 and not out["financialWrites"]
    assert b.windows[0] == (START, START + 100)


@pg
def test_terminal_receipt_checked_again_on_restart():
    v = Paper()
    scope = uuid4().hex
    with Session(DSN, scope, v) as s:
        s.recover()
        s.submit(opening)
        v.reports["go-1"] = Report("42", "EXPIRED", "0", [])
        assert s.recover()["phase"] == "READY"
        s.db.execute(
            "UPDATE ordivon_capital.usdm_orders SET executed='0.02' WHERE scope=%s", (s.scope,)
        )
    with Session(DSN, scope, v) as s:
        with pytest.raises(ValueError, match="incomplete trade coverage"):
            s.recover()


def test_live_mandate_requires_exact_local_binding_and_scope(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from ordivon_capital.governance import policy_decision as policy
    from ordivon_capital.trading.usdm_protocol import SYMBOLS

    root = Path(__file__).resolve().parents[1]
    scope = json.loads((root / "config/execution_policy.json").read_text())["binanceUsdm"]
    grant = tmp_path / "local.json"
    account = tmp_path / "fixture"
    monkeypatch.setattr(policy, "USDM_MANDATE", grant)

    def check():
        return policy.usdm_cap(root, account, SYMBOLS)

    assert check() == 0
    for mutation in (
        {"riskQuote": "101"},
        {"reinvestment": "NONE"},
        {"symbols": ["QQQUSDT"]},
        {"executionLane": "NON_LIVE"},
        {"orderSubmissionAdmission": "NOT_ADMITTED"},
        {"transferAuthorized": True},
        {"withdrawalAuthorized": True},
        {"account": "other"},
        {},
    ):
        grant.write_text(json.dumps(dict(binding=str(account), binanceUsdm={**scope, **mutation})))
        assert check() == (0 if mutation else 100)
    assert policy.usdm_cap(root, tmp_path / "other", SYMBOLS) == 0
    grant.write_text("{")
    assert check() == 0


def test_shared_budget_reinvests_net_only_and_keeps_mark_losses():
    from ordivon_capital.risk.risk_limit_evaluation import opening_capacity

    q = (Q, "LONG")
    s = ("SPYUSDT", "SHORT")
    u = ("UVXYUSDT", "LONG")
    size = {q: D(".05"), s: D(".1"), u: D(1)}
    entry = {q: D(600), s: D(400), u: D(10)}
    mark = {q: D(560), s: D(420), u: D(10)}
    assert opening_capacity(D(100), 0, size, entry, mark) == 14
    assert opening_capacity(D(100), -100000000, size, entry, mark) == 13
    assert opening_capacity(D(100), 1000000000, size, entry, mark) == 24
    assert opening_capacity(D(100), 1000000000, {}, {}, {}) == 110
    # Neither long nor short floating gains release new capital.
    assert opening_capacity(D(100), 0, {s: D(1)}, {s: D(90)}, {s: D(50)}) == 10
    assert opening_capacity(D(100), 0, size, entry, {q: D(640), s: D(350), u: D(10)}) == 18
    assert opening_capacity(D(100), 0, size, entry, {q: D(640), s: D(420), u: D(10)}) == 14
    assert opening_capacity(D(100), -10000000000, {}, {}, {}) == 0


@pg
def test_restart_preserves_spent_budget_from_fee_and_funding():
    from ordivon_capital.risk.risk_limit_evaluation import opening_capacity

    key = uuid4().hex
    v = Paper()
    with Session(DSN, key, v) as s:
        s.recover()
        s.submit(opening)
        v.now += 25
        v.reports["go-1"] = Report("42", "EXPIRED", "0.02", [trade])
        v.cash = "99.994"
        v.rates = [fee]
        v.positions = {(Q, "LONG"): D(".02")}
        assert s.recover()["phase"] == "READY"
    with Session(DSN, key, v) as s:
        assert s.recover()["phase"] == "READY"
        assert s.settled_minor == -600000
        prices = {(Q, "LONG"): D("600")}
        assert opening_capacity(s.limit, s.settled_minor, v.positions, prices, prices) == D(
            "87.994"
        )


@pg
def test_only_realized_net_can_expand_across_symbols_after_partial_close_and_restart():
    v = Paper()
    key = uuid4().hex
    # Existing unrelated wallet balance is not trading profit.
    v.cash = "500"
    with Session(DSN, key, v) as s:
        s.recover()
        with pytest.raises(ValueError, match="gross exposure"):
            s.submit(Intent("SPYUSDT", "early", "BUY", "LONG", "1", "100.01"))
        s.submit(opening)
        v.now += 25
        v.reports["go-1"] = Report("42", "EXPIRED", "0.02", [trade])
        v.rates = [Funding(Q, "909", START + 20, "0.02")]
        v.positions = {(Q, "LONG"): D(".02")}
        v.cash = "500.0152"
        assert s.recover()["reinvestable_minor"] == -480000
        s.submit(closing)
        v.now += 15
        partial = Fill(Q, "43", "101", START + 35, "SELL", "LONG", "0.01", "610", "0.00244", "0.1")
        v.reports["exit-1"] = Report("43", "EXPIRED", "0.01", [partial])
        v.positions = {(Q, "LONG"): D(".01")}
        v.cash = "500.11276"
        view = s.recover()
        assert view["reinvestable_minor"] == 10276000
        assert view["deferred_minor"] == 1000000
    with Session(DSN, key, v) as s:
        assert s.recover() == view == s.recover()
        with pytest.raises(ValueError, match="gross exposure"):
            s.submit(Intent("SPYUSDT", "excess", "BUY", "LONG", "1", "94.10276001"))
        s.submit(Intent(Q, "finish", "SELL", "LONG", "0.01", "610"))
        v.now += 10
        last = Fill(Q, "44", "102", START + 45, "SELL", "LONG", "0.01", "610", "0.00244", "0.1")
        v.reports["finish"] = Report("44", "FILLED", "0.01", [last])
        v.positions = {}
        v.cash = "500.21032"
        final = s.recover()
        assert final["reinvestable_minor"] == 21032000 and final["deferred_minor"] == 0
    with Session(DSN, key, v) as s:
        assert s.recover() == final
        with pytest.raises(ValueError, match="gross exposure"):
            s.submit(Intent("SPYUSDT", "excess", "BUY", "LONG", "1", "100.21032001"))
        s.submit(Intent("SPYUSDT", "reinvest", "BUY", "LONG", "1", "100.21032"))
        assert v.sent == ["go-1", "exit-1", "finish", "reinvest"]


@pg
def test_verified_wallet_flows_are_once_only_and_never_profit():
    from ordivon_capital.trading.usdm_protocol import CapitalFlow

    v = Paper()
    key = uuid4().hex
    deposit = CapitalFlow("900", START + 1, "50")
    withdrawal = CapitalFlow("901", START + 2, "-20")
    events = []
    v.capital_flows = lambda start, end: [f for f in events if start <= f.ts <= end]
    with Session(DSN, key, v) as s:
        s.recover()
        v.now += 1
        v.cash = "150"
        assert s.recover()["reasons"] == ["WALLET_DRIFT"]
        events.extend([deposit, deposit])
        view = s.recover()
        assert view["phase"] == "READY" and view["capital_minor"] == 5000000000
        assert view["wallet_minor"] == 15000000000 and view["reinvestable_minor"] == 0
        assert view["fills"] == view["funding_minor"] == view["fees_minor"] == 0
        with pytest.raises(ValueError, match="gross exposure"):
            s.submit(Intent(Q, "too-big", "BUY", "LONG", "0.20", "600"))
        events.append(withdrawal)
        v.now += 1
        v.cash = "130"
        after = s.recover()
        assert after["capital_minor"] == 3000000000 and after["reinvestable_minor"] == 0
        assert after["phase"] == "READY"
    with Session(DSN, key, v) as s:
        assert s.recover() == after
        events.append(CapitalFlow("900", START + 1, "51"))
        with pytest.raises(ValueError, match="conflicting"):
            s.recover(idle_refresh=True)
        assert s.phase == "RECONCILE"
        with pytest.raises(ValueError, match="reconciliation"):
            s.submit(opening)
        events.pop()
        assert s.recover() == after
        assert not v.sent


@pg
def test_failed_idle_read_invalidates_prior_ready_checkpoint():
    v = Paper()
    with Session(DSN, uuid4().hex, v) as s:
        assert s.recover()["phase"] == "READY"

        def timeout():
            raise TimeoutError()

        v.snapshot = timeout
        with pytest.raises(TimeoutError):
            s.recover(idle_refresh=True)
        with pytest.raises(ValueError, match="reconciliation"):
            s.submit(opening)
        assert not v.sent
