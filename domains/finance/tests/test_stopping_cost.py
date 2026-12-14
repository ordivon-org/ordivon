from decimal import Decimal as D
from decimal import localcontext
from itertools import product

import pytest
from test_execution_realism import MS, SYM, T0, sim

from ordivon_capital.research import stopping_cost as cost
from ordivon_capital.research.flow_credibility import _number
from ordivon_capital.research.opportunity_execution import plan
from ordivon_capital.research.perp_experiment import digest


def sample(side="LONG", limit=None):
    opened, closed = ("100.12", "101.18") if side == "LONG" else ("100.06", "101.24")
    spec = plan(
        "1" * 64, SYM, side, "0.12", T0, T0 + 300, limit or opened, closed, "0.05", 70, "1", 2000
    )
    e = sim(leg=side, entry_limit=limit or opened, exit_limit=closed)
    return spec, e | dict(tapeDigest="a" * 64)


def payment(t, rate="0.001"):
    return dict(time=T0 + t, rate=rate, markPrice="100")


def proof(*rows, **changes):
    b = (
        dict(
            state="OBSERVED",
            symbol=SYM,
            startMs=T0 - 100,
            endMs=T0 + 500,
            asOfMs=T0 + 3500,
            source="BINANCE_USDM_PUBLIC_FUNDING_HISTORY",
            venueCompleteness="UNKNOWN",
            events=list(rows),
            reasons=[],
        )
        | changes
    )
    return b | dict(digest=digest(b))


@pytest.mark.parametrize(
    "side,offset", list(product(["LONG", "SHORT"], [0, 100, 101, 300, 400, 401]))
)
def test_sign_held_interval_and_costs(side, offset):
    spec, e = sample(side)
    row = cost.point(spec, e, proof(payment(offset)), 1)
    sign = 1 if side == "LONG" else -1
    carry = -sign * D("0.012") if 100 < offset <= 400 else D(0)
    base = D("0.12") * D("99.99")
    net = D(e["netUSDT"]) + carry
    extra = D(e["feesUSDT"]) + sum(
        max(D(e[k]), 0) for k in ("spreadUSDT", "timingUSDT", "impactUSDT")
    )
    stress = D(e["netUSDT"]) + min(carry, 0) - extra
    assert row["state"] == "CLOSED" and row["holdMs"] == 300
    assert _number(row["netUSDT"]) == net and _number(row["stressUSDT"]) == stress
    assert _number(row["fundingUSDT"]) == carry
    assert _number(row["grossUSDT"]) - _number(row["feesUSDT"]) + carry == net
    assert +D(row["netBps"]) == net * 10000 / base
    assert +D(row["stressedBps"]) == stress * 10000 / base
    assert row["markBps"] == cost.visible(spec, e)


def test_separate_negative_funding_cost_from_credit_and_partial_size():
    spec, e = sample(limit="100.1")
    assert e["entry"]["filled"] == "0.05"
    a = cost.point(spec, e, proof(), 0)
    b = cost.point(spec, e, proof(payment(101), payment(200, "-0.002")), 12)
    assert D(b["fundingUSDT"]) == D("0.005")
    assert (
        D(b["stressUSDT"]) == D(a["stressUSDT"]) - D("0.005") - 12 * D("0.07") * D("99.99") / 10000
    )
    assert b["markBps"] == a["markBps"]


def test_no_entry_counts_miss_but_never_pays_funding():
    spec, e = sample(limit="100")
    row = cost.point(spec, e, proof(payment(120)), 7)
    assert row["state"] == "NO_ENTRY"
    assert D(row["stressedBps"]) == -7
    for k in ("fundingUSDT", "netUSDT", "feesUSDT", "grossUSDT", "netBps", "markBps"):
        assert D(row[k]) == 0


def test_mark_uses_only_entry_and_decision_touch():
    spec, e = sample()
    visible = cost.visible(spec, e)
    base = D("99.99") * D("0.12")
    assert (
        +D(visible)
        == (D("101") * D("0.12") * D("0.9996") - D("12.0134") * D("1.0004")) * 10000 / base
    )
    fields = ["decisionTouch", "decisionReceivedNs"]
    prefix = {k: e["exit"][k] for k in fields}
    damaged = e | dict(state="OPEN", exit=prefix, netUSDT=None, feesUSDT="0")
    assert cost.visible(spec, damaged) == visible
    assert cost.point(spec, damaged, proof(), 1) is None
    prefix["decisionReceivedNs"] = (T0 + 300) * MS + 1
    assert cost.visible(spec, damaged) is None
    assert cost.visible(spec, e | dict(exit=None)) is None


@pytest.mark.parametrize(
    "p",
    [
        None,
        proof(state="UNKNOWN"),
        proof(symbol="BADUSDT"),
        proof(startMs=T0 + 1),
        proof(endMs=T0 + 399),
        proof(asOfMs=T0 + 3499),
        proof(payment(110), payment(110)),
        proof(payment(120), payment(110)),
        proof(payment(501)),
        proof(payment(200, "NaN")),
        proof(payment(110, "1e-100000")),
        proof() | dict(events=[payment(101)]),
        proof(reasons=["CORRUPT"]),
        proof(source="OTHER"),
    ],
)
def test_funding_integrity(p):
    assert cost.point(*sample(), p, 1) is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("symbol", "ETHUSDT"),
        ("exitDecisionNs", (T0 + 301) * MS),
        ("grossUSDT", "100"),
        ("netUSDT", "100"),
        ("feesUSDT", "0"),
        ("financialWrites", True),
        ("fundingIncluded", True),
        ("tapeDigest", ""),
    ],
)
def test_reconcile_ioc_before_scoring(key, value):
    spec, e = sample()
    assert cost.point(spec, e | {key: value}, proof(), 1) is None


def test_deterministic_decimal_arithmetic():
    spec, e = sample()
    standard = cost.point(spec, e, proof(payment(250)), 1)
    with localcontext(prec=7):
        assert cost.point(spec, e, proof(payment(250)), 1) == standard


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("offset", [3000, 3050])
def test_decision_is_identical_when_future_arrival_is_removed(tmp_path, side, offset):
    from contextlib import closing

    from flow_market import DEPTH, SYMBOL, _event, prepare

    from ordivon_capital.applications.finance_p0 import replay
    from ordivon_capital.markets import usdm_tape as tape

    now = 1790000000000
    prepare(tmp_path, now)
    buy = side == "LONG"
    spec = plan(
        "a" * 64,
        SYMBOL,
        side,
        "1",
        now + 1000,
        now + offset,
        "101" if buy else "99",
        "99" if buy else "101",
        "1",
        100,
        "1",
        500,
    )

    def append(first, last):
        with closing(tape.writer(tmp_path)) as db:
            tape.commit(
                db,
                "public",
                f"public-{now}",
                [_event(now + 100 * i, 161 + i, DEPTH) for i in range(first, last + 1)],
            )

    append(1, 30)
    partial = replay(spec, tmp_path)
    assert partial["exit"] is None and partial["state"] == "INCOMPLETE"
    before = digest(partial)
    mark = cost.mark_at(tmp_path, spec, partial)
    assert mark is not None and before == digest(partial)
    append(31, 33)
    full = replay(spec, tmp_path)
    assert full["state"] == "CLOSED"
    assert mark == cost.mark_at(tmp_path, spec, partial) == cost.mark_at(tmp_path, spec, full)
    assert mark == cost.visible(spec, full)
    for changed in [dict(decisionReceivedNs=0), dict(decisionTouch="1"), dict(decisionMid="1")]:
        assert cost.mark_at(tmp_path, spec, full | dict(exit=full["exit"] | changed)) is None


@pytest.mark.parametrize("kind", ["epoch", "chain", "lag", "stale", "grid", "clock"])
def test_fault_inside_prefix_cannot_manufacture_a_mark(tmp_path, kind):
    from flow_market import DEPTH
    from test_passive_queue import sample as market_sample

    def damage(channel, i, row, data):
        if channel == DEPTH and i == 25:
            if kind == "epoch":
                row[2]["_epoch"] = "BREAK"
            if kind == "chain":
                data["pu"] -= 1
            if kind == "lag":
                data["T"] -= 1000
            if kind == "stale":
                data["E"] -= 1000
            if kind == "grid":
                data["b"][0][0] = "100.00001"
            if kind == "clock":
                data["T"] += 50

    spec, e = market_sample(tmp_path, change=damage, expected="INCOMPLETE")
    assert e["entry"] is not None and e["exit"] is None
    assert cost.mark_at(tmp_path, spec, e) is None


@pytest.mark.parametrize("delta,valid", [(401, True), (400, False), (350, False)])
def test_hour_witness_is_causal_per_actual_fill(delta, valid, monkeypatch):
    from ordivon_capital.markets import stopping_funding as sf

    spec, e = sample()
    # Rebase the hour boundary to the synthetic clock. Fill occurs at +400 ms.
    monkeypatch.setattr(sf, "HOUR_MS", T0 + delta)
    monkeypatch.setattr(sf, "_history", lambda *args: [])
    p = sf.settle(SYM, T0, T0 + 1000, T0 + 5000)
    assert p["state"] == "PREFIX" and p["reasons"] == ["FUNDING_UNCONFIRMED"]
    v = cost.point(spec, e, p, 1)
    assert bool(v) == valid
    if valid:
        assert v["fundingUSDT"] == "0" and v["exitReceivedMs"] == T0 + 400
        assert v["netUSDT"] == cost.point(spec, e, proof(), 1)["netUSDT"]
    assert cost.point(spec, e, p | dict(state="UNKNOWN"), 1) is None


@pytest.mark.parametrize("side,limit", [("LONG", "100"), ("SHORT", "101")])
def test_zero_fill_trace_and_cost_ignore_later_funding_failure(side, limit, monkeypatch):
    from test_optimal_stopping import GRID, trained

    from ordivon_capital.research import stopping_study as study
    from ordivon_capital.research.flow_contract import normalize

    spec, _ = sample(side, limit)
    plans = [spec | dict(exit_ms=T0 + h) for h in GRID]
    evidence = [
        sim(leg=side, entry_limit=limit, exit_ns=(T0 + h) * MS) | dict(tapeDigest="a" * 64)
        for h in GRID
    ]
    assert all(e["state"] == "NO_ENTRY" and D(e["entry"]["filled"]) == 0 for e in evidence)
    decision = dict(model=trained(), digest="b" * 64, action="OBSERVE")
    end = plans[-1]["exit_ms"] + spec["max_gap_ms"] + spec["latency_ms"]
    monkeypatch.setattr(cost, "mark_at", lambda _, p, e: cost.visible(p, e))
    labels = []
    for state, reasons in (
        ("OBSERVED", []),
        ("UNKNOWN", ["FUNDING_TIMEOUT"]),
        ("PREFIX", ["FUNDING_UNCONFIRMED"]),
    ):
        funding = proof(startMs=T0, endMs=end, asOfMs=end + 3000, state=state, reasons=reasons)
        label = study.label(
            decision, plans, evidence, funding, end + 3000, normalize({}), root=None
        )
        assert label["path"]["marks"] == ["0"] * 3
        labels.append(label)
    reference = labels[0]["receipt"]
    assert reference["state"] == "NO_ENTRY" and len(reference["trace"]) == 1
    assert reference["trace"][0]["reason"] == "NO_ENTRY"
    assert all(label["receipt"] == reference for label in labels)
    for label in labels:
        assert label["receipt"] == reference
        assert label["path"]["entryState"] == "NO_ENTRY"
        assert study.reconcile(label, decision)
        with monkeypatch.context() as m:
            m.setitem(label["path"]["points"][0], "fundingUSDT", "1")
            assert not study.reconcile(label, decision)


def test_miss_penalty_never_depends_on_funding_and_malformed_entry_cannot_be_a_miss():
    spec, e = sample(limit="100")
    expected = cost.point(spec, e, proof(), 7)
    assert expected is not None
    for late in (None, proof(state="UNKNOWN"), proof(state="PREFIX")):
        assert cost.point(spec, e, late, 7) == expected
    damaged = e | dict(entry=e["entry"] | dict(filled="0.1"))
    assert cost.point(spec, damaged, proof(), 7) is None
    assert cost.point(*sample(), proof(state="UNKNOWN"), 7) is None


@pytest.mark.parametrize("fault", ["MISSING", "PRICE_RULE", "FEE"])
def test_replay_requires_exit_contract_only_after_entry(tmp_path, monkeypatch, fault):
    from test_passive_queue import sample as market_sample

    from ordivon_capital.applications import finance_p0 as p0
    from ordivon_capital.markets import usdm_tape as tape
    from ordivon_capital.research.opportunity_execution import evidence_trip
    from ordivon_capital.research.registration_protocol import identity

    entered, closed = market_sample(tmp_path)
    miss = entered | dict(entry_limit="100")
    before = p0.replay(miss, tmp_path)
    assert before["state"] == "NO_ENTRY"
    initial = tape.contract_at
    calls = []

    def contract(root, symbol, at_ns):
        calls.append(at_ns)
        c = initial(root, symbol, at_ns)
        if at_ns == entered["exit_ms"] * MS:
            if fault == "MISSING":
                raise ValueError("NO_POINT_IN_TIME_CONTRACT")
            if fault == "FEE":
                return c | dict(takerFee="0.001")
            return c | dict(instrument=c["instrument"] | dict(status="HALT"))
        return c

    monkeypatch.setattr(tape, "contract_at", contract)
    assert p0.replay(miss, tmp_path) == before
    assert cost.mark_at(tmp_path, miss, before) == "0"
    assert calls == [miss["entry_ms"] * MS] * 2
    after = p0.replay(entered, tmp_path)
    assert after["state"] == "INCOMPLETE"
    expected = (
        "NO_POINT_IN_TIME_CONTRACT" if fault == "MISSING" else "CONTRACT_CHANGED_DURING_REPLAY"
    )
    assert after["reasons"] == [expected]
    assert after["entry"] == closed["entry"] and after["remaining"] == closed["entry"]["filled"]
    assert after["exit"] is None and after["netUSDT"] is None
    assert evidence_trip(identity(entered), entered, after) is None
    assert cost.mark_at(tmp_path, entered, after) is None
    assert cost.point(entered, after, proof(), 1) is None


def test_unfilled_needs_entry_contract_and_entry_book(tmp_path, monkeypatch):
    from test_passive_queue import sample as market_sample

    from ordivon_capital.applications import finance_p0 as p0
    from ordivon_capital.markets import usdm_tape as tape

    spec, _ = market_sample(tmp_path)
    miss = spec | dict(entry_limit="100")
    before = p0.replay(miss, tmp_path)
    assert before["state"] == "NO_ENTRY"

    def missing(root, symbol, at_ns):
        assert at_ns == spec["entry_ms"] * MS
        raise ValueError("NO_POINT_IN_TIME_CONTRACT")

    with monkeypatch.context() as m:
        m.setattr(tape, "contract_at", missing)
        absent = p0.replay(miss, tmp_path)
        assert absent["state"] == "INCOMPLETE"
        assert absent["entry"] is None and absent["reasons"] == ["NO_POINT_IN_TIME_CONTRACT"]
        assert cost.mark_at(tmp_path, miss, before) is None

    def empty(*args):
        yield from ()

    monkeypatch.setattr(tape, "scan", empty)
    assert p0.replay(miss, tmp_path)["state"] == "INCOMPLETE"
    assert cost.mark_at(tmp_path, miss, before) is None
