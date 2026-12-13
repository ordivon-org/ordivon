from contextlib import closing
from decimal import Decimal

import pytest
from test_usdm_selection import fixture as fixture
from test_usdm_selection import sample
from test_usdm_universe import NOW

from ordivon_capital.applications import finance_next as nxt
from ordivon_capital.applications import finance_p0 as p0
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape

TERMS = dict(
    experiment="a" * 64,
    side="SHORT",
    quantity="0.1",
    entry_ms=NOW + 500,
    exit_ms=NOW + 6000,
    entry_limit="99.99",
    exit_limit="100.02",
    max_gap_ms=2000,
    latency_ms=100,
    depth_fraction="1",
    planned_risk_usdt="1",
)


@pytest.fixture
def warm(fixture, monkeypatch):
    monkeypatch.setattr(p0, "owner_running", lambda p: True)
    monkeypatch.setattr(tape, "capacity", lambda p: True)
    monkeypatch.setattr(tape, "ROOT", fixture)
    commit(fixture, 1, "100.01")
    return fixture


def commit(root, i, ask):
    with closing(tape.writer(root)) as db:
        tape.health(db, "public", "RECEIVING", "session")
        tape.health(db, "public:AUSDT", "RECEIVING", "joined")
        row = dict(
            e="depthUpdate",
            s="AUSDT",
            E=NOW,
            T=NOW,
            U=10 + i,
            u=11 + i,
            pu=9 + i,
            b=[["100", "10"]],
            a=[[ask, "7"]],
        )
        packet = dict(stream="ausdt@depth20@100ms", data=row, _epoch="joined")
        tape.commit(db, "public", "session", [[NOW * p0.MS + i, i, packet]])


def query(goal, symbol="AUSDT", **kw):
    return p0.execute("next_market", dict(goal=goal, symbol=symbol, **kw))


def test_overview_is_actionable_and_pure(warm):
    result = p0.execute("next_market", {"goal": "OVERVIEW"})
    assert result["paperCandidates"] == result["depthReady"] == ["AUSDT"]
    assert result["contiguousLocalTrades"] == []
    assert result["canRequestFocus"] == ["CUSDT"]
    assert result["screen"]["entered"] is None
    assert {r["effect"] for r in result["calls"]} == {"READ"}
    frozen = p0.execute("universe", result["compare"]["args"])
    assert frozen["snapshotDigest"] == result["screen"]["digest"]
    assert frozen["state"] == "HISTORICAL"
    depth = query("DEPTH")
    assert depth["state"] == "READY"
    batch = p0.execute("read", depth["call"]["args"])
    assert batch["entries"][0]["epoch"] == depth["epoch"] == "joined"
    assert query("TRADES")["call"] is None
    assert query("DEPTH", "CUSDT")["call"]["effect"] == "PUBLIC_CAPTURE"
    assert "EXCLUDED_BY_SCREEN" in query("PAPER_IOC", "DUSDT")["reasons"]
    assert query("DEPTH", "ZUSDT")["reasons"] == ["UNKNOWN_SYMBOL"]
    r = query("PAPER_IOC")
    assert r["state"] == "NEEDS_TERMS" and r["call"] is None
    preview = query("PAPER_IOC", terms=TERMS)
    assert preview["state"] == "PREVIEW" and preview["call"]["effect"] == "CAPTURE_AND_RESEARCH_PG"
    assert Decimal(preview["requestedEntryNotionalUSDT"]) == Decimal("9.999")
    assert Decimal(preview["quote"]["minimumTicketUSDT"]) < Decimal("9.999")
    with closing(tape.reader(warm)) as db:
        assert not selection.leases(db, NOW)


@pytest.mark.parametrize(
    "terms,code",
    [
        ({"quantity": "0.001"}, "BELOW_VENUE_MINIMUM"),
        ({"entry_ms": NOW}, "PAST_DECISION"),
        ({"exit_ms": NOW}, "INVALID_TIMING"),
        ({"exit_ms": NOW + 10**10}, "OUTSIDE_LISTING"),
    ],
)
def test_invalid_terms_never_prompt_for_subscription(warm, terms, code):
    r = query("PAPER_IOC", "CUSDT", terms=TERMS | terms)
    assert r["state"] == "BLOCKED" and r["call"] is None and code in r["reasons"]


def test_stale_and_expensive_books_do_not_authorize_admission(warm, monkeypatch):
    commit(warm, 2, "101")
    assert query("DEPTH")["state"] == "READY"
    r = query("PAPER_IOC", terms=TERMS)
    assert r["state"] == "BLOCKED" and "WIDE_SPREAD" in r["reasons"]
    item = p0.universe(warm, symbol="AUSDT")["entries"][0]
    assert item["nextAction"] == "BLOCKED" and tuple(item["blockers"]) == tuple(r["reasons"])
    with pytest.raises(ValueError, match="LIQUIDITY_CHANGED"):
        p0.reserve(warm, TERMS | dict(symbol="AUSDT"))
    monkeypatch.setattr(nxt.time, "time_ns", lambda: (NOW + 900000) * p0.MS)
    assert "SCREEN_UNAVAILABLE" in query("PAPER_IOC")["reasons"]


def test_screen_diff_uses_sets_and_temporal_order(warm, monkeypatch):
    later = NOW + 50
    snap, contracts = sample(later)
    for row in snap["products"]:
        if row["symbol"] in ("DUSDT", "BUSDT"):
            row["eligible"] = not row["eligible"]
    with closing(tape.writer(warm)) as db:
        selection.publish(db, later * p0.MS, snap, contracts)
    monkeypatch.setattr(nxt.time, "time_ns", lambda: later * p0.MS)
    s = nxt.market(warm, dict(goal="OVERVIEW"), False)["screen"]
    assert (s["previousMs"], s["entered"], s["exited"]) == (NOW, 1, 1)


def test_recovery_excludes_expired_and_restarts_page_if_clock_or_receipts_change():
    rows = [
        dict(
            receipt=str(i) * 64,
            opportunity=str(i) * 64,
            state=st,
            evidence={"reasons": ["EXIT_EPOCH_BREAK"]},
            spec=TERMS | dict(symbol="AUSDT"),
        )
        for i, st in enumerate(["CLOSED", "REJECTED", "INCOMPLETE", "REGISTERED"])
    ]
    query = dict(goal="RECOVER", pending_only=True, limit=1)
    page = nxt.resume(rows, NOW, query)
    assert page["total"] == 4 and page["matched"] == 2
    row = page["entries"][0]
    assert row["nextAction"] == "WAIT_FOR_SWEEP" and row["call"]["effect"] == "READ"
    more = page["nextPage"]["args"]["query"]
    assert nxt.resume(rows, NOW, more)["entries"][0]["nextAction"] == "REVIEW_RULES"
    for changed in [nxt.resume(rows[1:], NOW, more), nxt.resume(rows, row["retryAtMs"], more)]:
        assert changed["reason"] == "REVISION_CHANGED"
        assert changed["restart"]["args"]["query"] == query
    assert (
        nxt.resume(rows, row["retryAtMs"], query)["entries"][0]["call"]["effect"] == "RESEARCH_PG"
    )
